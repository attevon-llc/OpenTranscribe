//! One role's admission: a bounded class queue and a fixed set of workers.
//!
//! The ordering is the engine's one [`ClassQueue`] (interactive before bulk before backfill,
//! backfill's minimum share, round robin over fairness keys), so `Text` calls are ordered by
//! the same rule as jobs and Embed. Each class holds at most `text.queue_size` calls; a call
//! beyond that is refused at once with `RESOURCE_EXHAUSTED` and a retry hint, never left to
//! wait. Each role has its own queue and workers, so a slow capability (PII on the CPU) never
//! delays another (a search query's embedding), in one process or split into services.
//!
//! The retry hint follows the core admission's rule: the expected wait for the calls ahead,
//! (depth + 1) × EWMA of a call's service time ÷ workers, clamped to
//! [`MIN_RETRY`]..[`MAX_RETRY`], and [`DEFAULT_RETRY`] before the first call finished.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_core::admission::{DEFAULT_RETRY, MAX_RETRY, MIN_RETRY};
use ot_engine_core::{
    AudioSeconds, Class, ClassQueue, EngineError, FairnessKey, QueueConfig, RejectReason,
};
use tokio::sync::oneshot;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use crate::roles::Role;

/// Weight of the newest sample in the service-time EWMA (the core admission's value).
const EWMA_ALPHA: f64 = 0.3;

/// A queued call: runs the backend and sends the reply; skips the work when the caller left.
type Work = Box<dyn FnOnce() + Send + 'static>;

/// Sizing of every role's lane (`[text]`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LaneConfig {
    /// Calls each class may queue per role (`text.queue_size`).
    pub queue_size: usize,
    /// Calls each role runs at once (`text.workers`).
    pub workers: usize,
    /// Backfill's minimum share (`admission.backfill_min_share`).
    pub backfill_min_share: f64,
}

/// One role's queue and workers.
#[derive(Debug)]
pub struct Lane {
    role: Role,
    queue: ClassQueue<Work>,
    workers: usize,
    service_s: Mutex<Option<f64>>,
}

impl Lane {
    /// A lane with `cfg.workers` workers spawned on the current runtime; they stop when `stop`
    /// is cancelled.
    pub(crate) fn start(role: Role, cfg: LaneConfig, stop: &CancellationToken) -> Arc<Self> {
        let lane = Arc::new(Self {
            role,
            queue: ClassQueue::new(&QueueConfig::new(cfg.queue_size, cfg.backfill_min_share)),
            workers: cfg.workers.max(1),
            service_s: Mutex::new(None),
        });
        for _ in 0..lane.workers {
            tokio::spawn(work(Arc::clone(&lane), stop.clone()));
        }
        lane
    }

    /// Calls waiting in `class`.
    #[must_use]
    pub fn depth(&self, class: Class) -> usize {
        self.queue.depth(class)
    }

    fn retry_hint(&self) -> Duration {
        let ewma = *self
            .service_s
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        ewma.map_or(DEFAULT_RETRY, |s| {
            #[expect(
                clippy::cast_precision_loss,
                reason = "queue depths and worker counts are far below 2^52"
            )]
            let wait = s * (self.queue.len() + 1) as f64 / self.workers as f64;
            Duration::from_secs_f64(wait.clamp(MIN_RETRY.as_secs_f64(), MAX_RETRY.as_secs_f64()))
        })
    }

    fn record(&self, took: Duration) {
        let mut ewma = self
            .service_s
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        let s = took.as_secs_f64();
        *ewma = Some(ewma.map_or(s, |old| EWMA_ALPHA.mul_add(s - old, old)));
    }

    /// Queues `call` in `class` and waits for its result. `cost` is the call's size in code
    /// points: the unit backfill's share is measured in on this queue.
    ///
    /// # Errors
    ///
    /// `RESOURCE_EXHAUSTED` (queue full, with the retry hint), `INTERNAL` when the backend
    /// panicked, or the backend's own error.
    pub async fn run<T: Send + 'static>(
        &self,
        class: Class,
        key: FairnessKey,
        cost: usize,
        call: impl FnOnce() -> Result<T, EngineError> + Send + 'static,
    ) -> Result<T, EngineError> {
        let (tx, rx) = oneshot::channel();
        let work: Work = Box::new(move || {
            if !tx.is_closed() {
                let _ = tx.send(call());
            }
        });
        #[expect(
            clippy::cast_precision_loss,
            reason = "a call is at most 64 x 2,000 code points"
        )]
        let cost = AudioSeconds(cost as f64);
        if self.queue.try_push(class, key, cost, work).is_err() {
            return Err(EngineError::ResourceExhausted {
                reason: RejectReason::QueueFull,
                retry_after: self.retry_hint(),
            });
        }
        rx.await.map_err(|_| {
            EngineError::Internal(format!("the {} backend did not answer", self.role))
        })?
    }
}

async fn work(lane: Arc<Lane>, stop: CancellationToken) {
    loop {
        let queued = tokio::select! {
            () = stop.cancelled() => return,
            q = lane.queue.pop() => q,
        };
        let started = Instant::now();
        // A panicking backend drops the reply sender, which the caller reports as INTERNAL.
        if let Err(e) = tokio::task::spawn_blocking(queued.item).await {
            tracing::error!(role = %lane.role, error = %e, "a text backend panicked");
        }
        lane.record(started.elapsed());
    }
}
