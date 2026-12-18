//! The batch driver: submits jobs to a [`BatchTarget`] on the schedule of the mix and counts what
//! came back.
//!
//! - Closed loop: `clients` tasks, each submitting its next job when the last one is done, until
//!   the window ends.
//! - Poisson: every job of `arrivals::poisson` is submitted at its time, whatever is in flight.
//!
//! A job finished inside the window counts toward throughput. One finished after it (jobs are
//! allowed `grace` to drain) is counted apart and not credited, so a long window and a short one
//! measure the same rate; one that outlives the grace is cancelled and counted as abandoned.

use std::future::Future;
use std::time::Duration;

use serde::Serialize;
use tokio::time::Instant;

use super::arrivals::{self, Order};
use super::corpus::Recording;
use super::hist::LatencyHist;
use super::mix::Arrival;
use crate::schedule::draw;

/// One job to submit.
#[derive(Debug, Clone)]
pub struct BatchJob {
    /// Idempotency key of the submit (a random v4 UUID, text form).
    pub job_id: String,
    /// The media's public id (opaque to the engine).
    pub file_ref: String,
    /// The recording.
    pub recording: Recording,
    /// Round-robin key inside the admission class: 16 bytes, one per client.
    pub fairness_key: [u8; 16],
}

/// How a submitted job ended.
#[derive(Debug, Clone, PartialEq)]
pub enum Outcome {
    /// A result came back.
    Done {
        /// Seconds of audio it covered (`JobResult.audio_duration_s`).
        audio_s: f64,
    },
    /// The engine refused for capacity (`RESOURCE_EXHAUSTED`).
    Exhausted,
    /// Anything else, with the engine's message.
    Failed(String),
}

/// Where jobs go.
pub trait BatchTarget: Send + Sync {
    /// Submits `job` and waits for its end.
    fn submit(&self, job: &BatchJob) -> impl Future<Output = Outcome> + Send;
    /// Asks the engine to stop `job_id`; best effort.
    fn cancel(&self, job_id: &str) -> impl Future<Output = ()> + Send;
}

/// What a batch run counted.
#[derive(Debug, Default)]
pub(crate) struct BatchStats {
    /// Jobs submitted.
    pub submitted: u64,
    /// Jobs finished with a result inside the window.
    pub completed: u64,
    /// Jobs finished with a result after the window, inside the grace.
    pub completed_after_window: u64,
    /// Jobs the engine failed.
    pub failed: u64,
    /// `RESOURCE_EXHAUSTED` answers.
    pub exhausted: u64,
    /// Jobs still running when the grace ended; cancelled.
    pub abandoned: u64,
    /// Audio seconds of the jobs completed inside the window.
    pub audio_s: f64,
    /// Submit-to-result time of the jobs that completed.
    pub latency: LatencyHist,
    /// The first few failure messages.
    pub failures: Vec<String>,
}

/// The most failure messages kept.
const KEPT_FAILURES: usize = 5;

impl BatchStats {
    fn merge(&mut self, other: Self) {
        self.submitted += other.submitted;
        self.completed += other.completed;
        self.completed_after_window += other.completed_after_window;
        self.failed += other.failed;
        self.exhausted += other.exhausted;
        self.abandoned += other.abandoned;
        self.audio_s += other.audio_s;
        self.latency.merge(&other.latency);
        let room = KEPT_FAILURES.saturating_sub(self.failures.len());
        self.failures.extend(other.failures.into_iter().take(room));
    }
}

/// What a run plays.
#[derive(Debug, Clone)]
pub(crate) struct Plan {
    /// Seed of the order and the arrivals.
    pub seed: u64,
    /// How jobs arrive.
    pub arrival: Arrival,
    /// The recordings in the run's order.
    pub order: Order,
}

/// The window and the grace after it.
#[derive(Debug, Clone, Copy, Serialize)]
pub struct Timing {
    /// Jobs are submitted for this long.
    #[serde(serialize_with = "secs")]
    pub window: Duration,
    /// In-flight jobs get this much longer.
    #[serde(serialize_with = "secs")]
    pub grace: Duration,
}

fn secs<S: serde::Serializer>(d: &Duration, s: S) -> Result<S::Ok, S::Error> {
    s.serialize_f64(d.as_secs_f64())
}

/// A client that fails this many jobs in a row stops: a broken engine is not hammered for the
/// rest of the window.
const MAX_CONSECUTIVE_FAILURES: u32 = 10;
/// How long a closed-loop client waits after a refused or failed job.
const RETRY_PAUSE: Duration = Duration::from_millis(250);

fn new_job(recording: Recording, fairness_key: [u8; 16]) -> BatchJob {
    BatchJob {
        job_id: uuid::Uuid::new_v4().to_string(),
        file_ref: uuid::Uuid::new_v4().to_string(),
        recording,
        fairness_key,
    }
}

/// Plays `plan` against `target`.
pub(crate) async fn drive<T: BatchTarget>(target: &T, plan: &Plan, timing: Timing) -> BatchStats {
    let start = Instant::now();
    let ends = (start + timing.window, start + timing.window + timing.grace);
    let mut stats = BatchStats::default();
    let parts: Vec<BatchStats> = match &plan.arrival {
        Arrival::ClosedLoop { clients } => {
            let loops = (0..*clients).map(|client| async move {
                let mut mine = BatchStats::default();
                let mut failures_in_a_row = 0;
                for k in 0.. {
                    if Instant::now() >= ends.0 || failures_in_a_row >= MAX_CONSECUTIVE_FAILURES {
                        break;
                    }
                    let mut key = [0_u8; 16];
                    key[..4].copy_from_slice(&client.to_le_bytes());
                    let recording = plan.order.closed_loop(client, *clients, k).clone();
                    if run_one(target, new_job(recording, key), ends, &mut mine).await {
                        failures_in_a_row = 0;
                    } else {
                        failures_in_a_row += 1;
                        tokio::time::sleep(RETRY_PAUSE).await;
                    }
                }
                mine
            });
            futures_util::future::join_all(loops).await
        }
        Arrival::Poisson { rate_per_s } => {
            let planned = arrivals::poisson(
                plan.seed,
                &plan.order,
                *rate_per_s,
                timing.window.as_secs_f64(),
            );
            let runs = planned.iter().map(|p| async move {
                tokio::time::sleep_until(start + Duration::from_secs_f64(p.at_s)).await;
                let mut mine = BatchStats::default();
                let job = new_job(plan.order.at(p.index).clone(), fairness(plan.seed, p.index));
                run_one(target, job, ends, &mut mine).await;
                mine
            });
            futures_util::future::join_all(runs).await
        }
    };
    for part in parts {
        stats.merge(part);
    }
    stats
}

/// A fairness key per arrival: Poisson jobs come from many independent users.
fn fairness(seed: u64, index: usize) -> [u8; 16] {
    let mut key = [0_u8; 16];
    key[..8].copy_from_slice(&draw(seed, index, "owner").to_le_bytes());
    key
}

async fn run_one<T: BatchTarget>(
    target: &T,
    job: BatchJob,
    (window_end, hard_end): (Instant, Instant),
    stats: &mut BatchStats,
) -> bool {
    stats.submitted += 1;
    let began = Instant::now();
    let Ok(outcome) = tokio::time::timeout_at(hard_end, target.submit(&job)).await else {
        stats.abandoned += 1;
        target.cancel(&job.job_id).await;
        return false;
    };
    let ok = matches!(outcome, Outcome::Done { .. });
    match outcome {
        Outcome::Done { audio_s } => {
            stats.latency.record(began.elapsed());
            if Instant::now() <= window_end {
                stats.completed += 1;
                stats.audio_s += audio_s;
            } else {
                stats.completed_after_window += 1;
            }
        }
        Outcome::Exhausted => stats.exhausted += 1,
        Outcome::Failed(message) => {
            stats.failed += 1;
            if stats.failures.len() < KEPT_FAILURES {
                stats.failures.push(message);
            }
        }
    }
    ok
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;
    use std::sync::Mutex;

    use super::*;

    /// Every job takes `took` and then gives `outcome`.
    struct Fake {
        took: Duration,
        outcome: Outcome,
        cancelled: Mutex<Vec<String>>,
    }

    impl Fake {
        fn new(took: Duration, outcome: Outcome) -> Self {
            Self {
                took,
                outcome,
                cancelled: Mutex::new(Vec::new()),
            }
        }
    }

    impl BatchTarget for Fake {
        async fn submit(&self, _job: &BatchJob) -> Outcome {
            tokio::time::sleep(self.took).await;
            self.outcome.clone()
        }

        async fn cancel(&self, job_id: &str) {
            self.cancelled.lock().unwrap().push(job_id.to_owned());
        }
    }

    fn plan(arrival: Arrival) -> Plan {
        let recordings: Vec<Recording> = (0..4)
            .map(|i| Recording {
                id: format!("R{i}"),
                path: PathBuf::from(format!("/a/R{i}.wav")),
                file_name: format!("R{i}.wav"),
                duration_s: Some(100.0),
            })
            .collect();
        Plan {
            seed: 1,
            arrival,
            order: Order::new(1, &recordings).unwrap(),
        }
    }

    const fn timing(window_s: u64, grace_s: u64) -> Timing {
        Timing {
            window: Duration::from_secs(window_s),
            grace: Duration::from_secs(grace_s),
        }
    }

    #[tokio::test(start_paused = true)]
    async fn only_jobs_finished_inside_the_window_are_credited() {
        let target = Fake::new(Duration::from_secs(10), Outcome::Done { audio_s: 100.0 });
        let stats = drive(
            &target,
            &plan(Arrival::ClosedLoop { clients: 2 }),
            timing(35, 20),
        )
        .await;
        // Each client finishes jobs at 10, 20 and 30 s, and a fourth at 40 s, after the window.
        assert_eq!(
            (
                stats.submitted,
                stats.completed,
                stats.completed_after_window
            ),
            (8, 6, 2)
        );
        assert!((stats.audio_s - 600.0).abs() < f64::EPSILON);
        assert_eq!(stats.latency.count(), 8);
    }

    #[tokio::test(start_paused = true)]
    async fn a_job_that_outlives_the_grace_is_cancelled_and_not_counted_done() {
        let target = Fake::new(Duration::from_secs(1000), Outcome::Done { audio_s: 1.0 });
        let stats = drive(
            &target,
            &plan(Arrival::ClosedLoop { clients: 2 }),
            timing(10, 5),
        )
        .await;
        assert_eq!(
            (stats.submitted, stats.abandoned, stats.completed),
            (2, 2, 0)
        );
        assert_eq!(target.cancelled.lock().unwrap().len(), 2);
    }

    #[tokio::test(start_paused = true)]
    async fn a_client_stops_after_ten_failures_in_a_row_and_few_messages_are_kept() {
        let target = Fake::new(Duration::from_millis(1), Outcome::Failed("boom".into()));
        let stats = drive(
            &target,
            &plan(Arrival::ClosedLoop { clients: 1 }),
            timing(3600, 5),
        )
        .await;
        assert_eq!((stats.submitted, stats.failed), (10, 10));
        assert_eq!(stats.failures.len(), KEPT_FAILURES);
    }

    #[tokio::test(start_paused = true)]
    async fn refusals_for_capacity_are_counted_apart_from_failures() {
        let target = Fake::new(Duration::from_millis(1), Outcome::Exhausted);
        let stats = drive(
            &target,
            &plan(Arrival::ClosedLoop { clients: 1 }),
            timing(5, 5),
        )
        .await;
        assert!(stats.exhausted > 0);
        assert_eq!((stats.failed, stats.completed), (0, 0));
    }

    #[tokio::test(start_paused = true)]
    async fn poisson_submits_exactly_the_planned_arrivals() {
        let p = plan(Arrival::Poisson { rate_per_s: 0.5 });
        let planned = arrivals::poisson(p.seed, &p.order, 0.5, 100.0).len() as u64;
        assert!(planned > 20, "{planned}");
        let target = Fake::new(Duration::from_secs(1), Outcome::Done { audio_s: 10.0 });
        let stats = drive(&target, &p, timing(100, 10)).await;
        assert_eq!(stats.submitted, planned);
        assert_eq!(stats.completed + stats.completed_after_window, planned);
    }
}
