//! Dynamic batching under Poisson arrivals (S14), with Triton's dynamic-batcher semantics: a
//! batch is dispatched when `max_batch` requests are queued or the oldest request has waited
//! `max_queue_delay`, whichever comes first, and only when the single model instance is free.
//!
//! Three parts: the shared policy, a deterministic event simulation (what the unit tests pin
//! down), and a real-time runner that puts the same policy in front of a real executor on the GPU.
//! Triton user guide, "Dynamic Batcher": `preferred_batch_size`, `max_queue_delay_microseconds`.

use std::sync::mpsc::{RecvTimeoutError, sync_channel};
use std::time::{Duration, Instant};

use serde::Serialize;

use crate::stats::{Summary, summarize};

/// The dispatch rule.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BatchPolicy {
    /// Largest batch.
    pub max_batch: usize,
    /// Longest the oldest request waits for company.
    pub max_queue_delay: Duration,
}

impl BatchPolicy {
    /// Whether a queue of `queued` requests whose oldest has waited `oldest_wait` goes now.
    #[must_use]
    pub fn ready(&self, queued: usize, oldest_wait: Duration) -> bool {
        queued >= self.max_batch || oldest_wait >= self.max_queue_delay
    }

    /// Time left before the delay rule fires for a request that has waited `oldest_wait`.
    #[must_use]
    pub fn time_left(&self, oldest_wait: Duration) -> Duration {
        self.max_queue_delay.saturating_sub(oldest_wait)
    }
}

/// Outcome of a simulated or real run.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Outcome {
    /// Queue wait of every request, seconds.
    pub queue_s: Vec<f64>,
    /// Size of every batch.
    pub batch_sizes: Vec<usize>,
    /// Compute seconds of every batch.
    pub batch_compute_s: Vec<f64>,
    /// Time from the first arrival to the end of the last batch, seconds.
    pub makespan_s: f64,
}

/// Single-server event simulation of `policy` over sorted `arrivals` (seconds), with a batch of
/// `n` taking `compute_s(n)` seconds.
#[must_use]
pub fn simulate(
    arrivals: &[f64],
    compute_s: &dyn Fn(usize) -> f64,
    policy: BatchPolicy,
) -> Outcome {
    let delay = policy.max_queue_delay.as_secs_f64();
    let mut out = Outcome::default();
    let (mut free_at, mut i) = (0.0f64, 0usize);
    while i < arrivals.len() {
        let first = arrivals[i];
        let full_at = arrivals
            .get(i + policy.max_batch - 1)
            .copied()
            .unwrap_or(f64::INFINITY);
        let dispatch = free_at.max((first + delay).min(full_at));
        let mut j = i;
        while j < arrivals.len() && j - i < policy.max_batch && arrivals[j] <= dispatch {
            j += 1;
        }
        let compute = compute_s(j - i);
        out.queue_s
            .extend(arrivals[i..j].iter().map(|a| dispatch - a));
        out.batch_sizes.push(j - i);
        out.batch_compute_s.push(compute);
        free_at = dispatch + compute;
        i = j;
    }
    out.makespan_s = arrivals.first().map_or(0.0, |first| free_at - first);
    out
}

/// Per-cell report of a sweep.
#[derive(Debug, Clone, Serialize)]
pub struct CellReport {
    /// Policy batch cap.
    pub max_batch: usize,
    /// Policy delay, ms.
    pub max_queue_delay_ms: f64,
    /// Offered load as a fraction of solo capacity.
    pub load_fraction: f64,
    /// Offered rate, requests per second.
    pub offered_rate: f64,
    /// Requests completed.
    pub requests: usize,
    /// Completed requests per second of makespan.
    pub throughput: f64,
    /// Queue wait, ms.
    pub queue_ms: Option<Summary>,
    /// Batch compute time, ms (per request: its batch's time).
    pub compute_ms: Option<Summary>,
    /// Queue plus compute, ms.
    pub total_ms: Option<Summary>,
    /// Mean batch size.
    pub mean_batch: f64,
}

/// Turns an outcome into a report row.
#[must_use]
pub fn report(
    policy: BatchPolicy,
    load_fraction: f64,
    offered_rate: f64,
    outcome: &Outcome,
) -> CellReport {
    let queue_ms: Vec<f64> = outcome.queue_s.iter().map(|q| q * 1e3).collect();
    let compute_ms: Vec<f64> = outcome
        .batch_sizes
        .iter()
        .zip(&outcome.batch_compute_s)
        .flat_map(|(n, c)| std::iter::repeat_n(c * 1e3, *n))
        .collect();
    let total_ms: Vec<f64> = queue_ms
        .iter()
        .zip(&compute_ms)
        .map(|(q, c)| q + c)
        .collect();
    let requests = outcome.queue_s.len();
    CellReport {
        max_batch: policy.max_batch,
        max_queue_delay_ms: policy.max_queue_delay.as_secs_f64() * 1e3,
        load_fraction,
        offered_rate,
        requests,
        throughput: if outcome.makespan_s > 0.0 {
            requests as f64 / outcome.makespan_s
        } else {
            0.0
        },
        queue_ms: summarize(&queue_ms),
        compute_ms: summarize(&compute_ms),
        total_ms: summarize(&total_ms),
        mean_batch: requests as f64 / outcome.batch_sizes.len().max(1) as f64,
    }
}

/// The knee: the smallest batch cap whose throughput is within `tolerance` of the peak and whose
/// p95 total latency meets `budget_ms`. `cells` are the rows of one (delay, load) group.
#[must_use]
pub fn knee(cells: &[CellReport], tolerance: f64, budget_ms: f64) -> Option<usize> {
    let peak = cells.iter().map(|c| c.throughput).fold(0.0, f64::max);
    cells
        .iter()
        .filter(|c| c.throughput >= peak * (1.0 - tolerance))
        .filter(|c| c.total_ms.as_ref().is_some_and(|t| t.p95 <= budget_ms))
        .map(|c| c.max_batch)
        .min()
}

/// An executor that runs a batch of `n` requests to completion.
pub trait Executor: Sync {
    /// Runs one batch.
    ///
    /// # Errors
    /// Engine failure.
    fn run_batch(&self, n: usize) -> Result<(), Box<dyn std::error::Error + Send + Sync>>;
}

/// Plays `arrivals` in real time into a bounded queue and dispatches with `policy` on the calling
/// thread, one batch at a time.
///
/// # Errors
/// The first executor failure.
pub fn run_realtime(
    executor: &dyn Executor,
    arrivals: &[f64],
    policy: BatchPolicy,
) -> Result<Outcome, Box<dyn std::error::Error + Send + Sync>> {
    let capacity = policy.max_batch.max(1) * 256;
    std::thread::scope(|scope| {
        let (tx, rx) = sync_channel::<Instant>(capacity);
        scope.spawn(move || {
            let start = Instant::now();
            for t in arrivals {
                if let Some(wait) = Duration::from_secs_f64(*t).checked_sub(start.elapsed()) {
                    std::thread::sleep(wait);
                }
                if tx.send(Instant::now()).is_err() {
                    return;
                }
            }
        });
        let mut out = Outcome::default();
        let mut pending: Vec<Instant> = Vec::new();
        let (mut first_seen, mut last_end): (Option<Instant>, Option<Instant>) = (None, None);
        loop {
            if pending.is_empty() {
                match rx.recv() {
                    Ok(t) => pending.push(t),
                    Err(_) => break,
                }
            }
            loop {
                let waited = pending[0].elapsed();
                if policy.ready(pending.len(), waited) {
                    break;
                }
                match rx.recv_timeout(policy.time_left(waited)) {
                    Ok(t) => pending.push(t),
                    Err(RecvTimeoutError::Timeout) => {}
                    Err(RecvTimeoutError::Disconnected) => break,
                }
            }
            let take = pending.len().min(policy.max_batch);
            let batch: Vec<Instant> = pending.drain(..take).collect();
            first_seen.get_or_insert(batch[0]);
            let dispatched = Instant::now();
            out.queue_s.extend(
                batch
                    .iter()
                    .map(|t| dispatched.duration_since(*t).as_secs_f64()),
            );
            executor.run_batch(batch.len())?;
            out.batch_sizes.push(batch.len());
            out.batch_compute_s.push(dispatched.elapsed().as_secs_f64());
            last_end = Some(Instant::now());
        }
        out.makespan_s = first_seen
            .zip(last_end)
            .map_or(0.0, |(a, b)| b.duration_since(a).as_secs_f64());
        Ok(out)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const MS: f64 = 0.001;

    fn policy(max_batch: usize, delay_ms: f64) -> BatchPolicy {
        BatchPolicy {
            max_batch,
            max_queue_delay: Duration::from_secs_f64(delay_ms * MS),
        }
    }

    fn near(a: f64, b: f64) -> bool {
        (a - b).abs() < 1e-9
    }

    #[test]
    fn the_policy_fires_on_size_or_age() {
        let p = policy(4, 10.0);
        assert!(!p.ready(3, Duration::from_millis(9)));
        assert!(p.ready(4, Duration::ZERO));
        assert!(p.ready(1, Duration::from_millis(10)));
        assert_eq!(
            p.time_left(Duration::from_millis(4)),
            Duration::from_millis(6)
        );
        assert_eq!(p.time_left(Duration::from_millis(40)), Duration::ZERO);
    }

    #[test]
    fn with_no_delay_sparse_requests_run_alone_without_queueing() {
        let arrivals = [0.0, 1.0, 2.0];
        let out = simulate(&arrivals, &|_| 0.1, policy(8, 0.0));
        assert_eq!(out.batch_sizes, vec![1, 1, 1]);
        assert!(out.queue_s.iter().all(|q| near(*q, 0.0)));
    }

    #[test]
    fn a_delay_lets_close_requests_share_a_batch_up_to_the_cap() {
        let arrivals: Vec<f64> = (0..10).map(|i| i as f64 * 2.0 * MS).collect();
        let out = simulate(&arrivals, &|_| 5.0 * MS, policy(4, 10.0));
        assert_eq!(out.batch_sizes, vec![4, 4, 2]);
        assert!(
            near(out.queue_s[0], 6.0 * MS),
            "first request waits for the fourth: {}",
            out.queue_s[0]
        );
        assert_eq!(out.queue_s.len(), 10);
    }

    #[test]
    fn a_busy_server_fills_batches_to_the_cap_whatever_the_delay() {
        let arrivals = vec![0.0; 9];
        let out = simulate(&arrivals, &|_| 0.1, policy(4, 0.0));
        assert_eq!(out.batch_sizes, vec![4, 4, 1]);
        assert!(near(out.makespan_s, 0.3));
    }

    #[test]
    fn report_rows_carry_policy_throughput_and_mean_batch() {
        let arrivals: Vec<f64> = (0..10).map(|i| i as f64 * 2.0 * MS).collect();
        let p = policy(4, 10.0);
        let out = simulate(&arrivals, &|n| (2.0 + n as f64) * MS, p);
        let row = report(p, 0.5, 100.0, &out);
        assert_eq!((row.max_batch, row.requests), (4, 10));
        assert!(near(row.mean_batch, 10.0 / 3.0));
        assert!(row.throughput > 0.0);
        let total = row.total_ms.unwrap().p50;
        let queue = row.queue_ms.unwrap().p50;
        assert!(total > queue);
    }

    fn row(max_batch: usize, throughput: f64, p95: f64) -> CellReport {
        CellReport {
            max_batch,
            max_queue_delay_ms: 5.0,
            load_fraction: 0.9,
            offered_rate: 0.0,
            requests: 100,
            throughput,
            queue_ms: None,
            compute_ms: None,
            total_ms: Some(Summary {
                n: 100,
                mean: p95,
                min: p95,
                p50: p95,
                p90: p95,
                p95,
                p99: p95,
                max: p95,
            }),
            mean_batch: 1.0,
        }
    }

    #[test]
    fn the_knee_is_the_smallest_cap_near_peak_throughput_within_the_latency_budget() {
        let cells = [
            row(1, 50.0, 80.0),
            row(4, 96.0, 120.0),
            row(8, 100.0, 200.0),
            row(16, 101.0, 900.0),
        ];
        // peak 101: batches 4, 8, 16 are within 5%; 16 misses the 500 ms budget; 4 is smallest
        assert_eq!(knee(&cells, 0.05, 500.0), Some(4));
        assert_eq!(knee(&cells, 0.05, 100.0), None);
        assert_eq!(knee(&[], 0.05, 100.0), None);
    }

    struct Instant0;

    impl Executor for Instant0 {
        fn run_batch(&self, _: usize) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
            Ok(())
        }
    }

    #[test]
    fn the_realtime_runner_serves_every_request_in_batches_no_larger_than_the_cap() {
        let arrivals: Vec<f64> = (0..40).map(|i| i as f64 * 0.5 * MS).collect();
        let out = run_realtime(&Instant0, &arrivals, policy(8, 2.0)).unwrap();
        assert_eq!(out.queue_s.len(), 40);
        assert_eq!(out.batch_sizes.iter().sum::<usize>(), 40);
        assert!(out.batch_sizes.iter().all(|n| (1..=8).contains(n)));
        assert!(out.makespan_s > 0.0);
    }
}
