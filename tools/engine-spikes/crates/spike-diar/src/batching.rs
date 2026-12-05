//! The dynamic-batching sweep's pure logic: the batcher's decision rule (Triton's dynamic batcher
//! semantics), seeded Poisson arrivals, and the knee.
//!
//! Triton user guide, `batcher.md` ("Dynamic Batcher"): a batch launches when it reaches a
//! preferred size, or when the oldest queued request has waited `max_queue_delay_microseconds`,
//! whichever comes first. With a zero delay a request never waits for company.

use std::time::Duration;

use rand::SeedableRng;
use rand_chacha::ChaCha8Rng;
use rand_distr::{Distribution, Exp};
use serde::Serialize;

/// A batcher's parameters.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct Policy {
    /// Preferred and maximum batch size.
    pub batch: usize,
    /// Longest the oldest request waits for the batch to fill.
    #[serde(serialize_with = "as_millis")]
    pub max_queue_delay: Duration,
}

fn as_millis<S: serde::Serializer>(delay: &Duration, serializer: S) -> Result<S::Ok, S::Error> {
    serializer.serialize_f64(delay.as_secs_f64() * 1e3)
}

/// What the worker does next.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    /// Nothing queued: block for the next arrival.
    Idle,
    /// Wait this long for more arrivals, then decide again.
    Wait(Duration),
    /// Run a batch of this many requests now.
    Launch(usize),
}

/// The batcher's decision for a queue of `queue_len` requests whose oldest has waited
/// `oldest_wait`.
#[must_use]
pub fn next_action(queue_len: usize, oldest_wait: Option<Duration>, policy: Policy) -> Action {
    let Some(waited) = oldest_wait.filter(|_| queue_len > 0) else {
        return Action::Idle;
    };
    if queue_len >= policy.batch {
        return Action::Launch(policy.batch);
    }
    match policy.max_queue_delay.checked_sub(waited) {
        Some(remaining) if !remaining.is_zero() => Action::Wait(remaining),
        _ => Action::Launch(queue_len),
    }
}

/// Arrival offsets of a Poisson process at `rate_per_s`, from a seeded generator.
///
/// A non-positive or non-finite rate yields no arrivals.
#[must_use]
pub fn poisson_arrivals(rate_per_s: f64, count: usize, seed: u64) -> Vec<Duration> {
    if !(rate_per_s.is_finite() && rate_per_s > 0.0) {
        return Vec::new();
    }
    let Ok(exp) = Exp::new(rate_per_s) else {
        return Vec::new();
    };
    let mut rng = ChaCha8Rng::seed_from_u64(seed);
    let mut elapsed = 0.0_f64;
    (0..count)
        .map(|_| {
            elapsed += exp.sample(&mut rng);
            Duration::from_secs_f64(elapsed)
        })
        .collect()
}

/// One cell of the sweep, reduced to what the knee needs.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CellSummary {
    /// Batch size of the cell.
    pub batch: usize,
    /// Completed requests per second.
    pub throughput_per_s: f64,
    /// 95th percentile of queue plus compute time, milliseconds.
    pub p95_total_ms: f64,
}

/// The knee: the smallest batch whose throughput is within `tolerance` of the peak and whose p95
/// meets `budget_ms`. `None` when no cell meets the budget.
#[must_use]
pub fn knee(cells: &[CellSummary], tolerance: f64, budget_ms: f64) -> Option<usize> {
    let peak = cells
        .iter()
        .map(|c| c.throughput_per_s)
        .fold(0.0_f64, f64::max);
    cells
        .iter()
        .filter(|c| c.throughput_per_s >= peak * (1.0 - tolerance) && c.p95_total_ms <= budget_ms)
        .map(|c| c.batch)
        .min()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy(batch: usize, delay_ms: u64) -> Policy {
        Policy {
            batch,
            max_queue_delay: Duration::from_millis(delay_ms),
        }
    }

    #[test]
    fn a_full_queue_launches_the_preferred_size() {
        assert_eq!(
            next_action(9, Some(Duration::ZERO), policy(8, 5)),
            Action::Launch(8)
        );
        // exactly the preferred size launches at once, without waiting out the delay
        assert_eq!(
            next_action(8, Some(Duration::ZERO), policy(8, 5)),
            Action::Launch(8)
        );
    }

    #[test]
    fn a_short_queue_waits_out_the_remaining_delay_then_flushes() {
        let p = policy(8, 5);
        assert_eq!(
            next_action(3, Some(Duration::from_millis(2)), p),
            Action::Wait(Duration::from_millis(3))
        );
        assert_eq!(
            next_action(3, Some(Duration::from_millis(5)), p),
            Action::Launch(3)
        );
        assert_eq!(
            next_action(3, Some(Duration::from_millis(9)), p),
            Action::Launch(3)
        );
    }

    #[test]
    fn a_zero_delay_never_waits_for_company() {
        assert_eq!(
            next_action(1, Some(Duration::ZERO), policy(8, 0)),
            Action::Launch(1)
        );
    }

    #[test]
    fn an_empty_queue_is_idle() {
        assert_eq!(next_action(0, None, policy(8, 5)), Action::Idle);
        assert_eq!(
            next_action(0, Some(Duration::from_millis(1)), policy(8, 5)),
            Action::Idle
        );
    }

    #[test]
    fn arrivals_are_seeded_increasing_and_at_the_requested_rate() {
        let a = poisson_arrivals(1000.0, 20_000, 42);
        assert_eq!(a, poisson_arrivals(1000.0, 20_000, 42));
        assert_ne!(a, poisson_arrivals(1000.0, 20_000, 43));
        assert!(a.windows(2).all(|w| w[0] <= w[1]));
        let mean_interval = a.last().unwrap().as_secs_f64() / 20_000.0;
        assert!((mean_interval - 0.001).abs() < 0.00005, "{mean_interval}");
        assert!(poisson_arrivals(0.0, 5, 1).is_empty());
        assert!(poisson_arrivals(f64::NAN, 5, 1).is_empty());
    }

    #[test]
    fn knee_is_the_smallest_batch_near_peak_within_budget() {
        let cell = |batch, tp, p95| CellSummary {
            batch,
            throughput_per_s: tp,
            p95_total_ms: p95,
        };
        let cells = [
            cell(1, 400.0, 3.0),
            cell(4, 900.0, 6.0),
            cell(8, 960.0, 9.0),
            cell(16, 1000.0, 14.0),
            cell(32, 1010.0, 40.0),
        ];
        // peak 1010; within 5% is >= 959.5: batches 8, 16, 32; budget 20 ms removes 32
        assert_eq!(knee(&cells, 0.05, 20.0), Some(8));
        assert_eq!(knee(&cells, 0.05, 2.0), None);
    }
}
