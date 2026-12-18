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
//!
//! **Backfill is throttled while audio work is in flight** (the owner's class rule: indexing,
//! NER/PII, toxicity and re-embeds are backfill and give way to ASR and diarization). While the
//! [`AudioBacklog`] reports work, a role runs at most one backfill call at a time and never
//! starts one while an interactive or bulk call waits (the queue's order); the rest wait in the
//! queue and keep their place. Not a stop: one backfill call keeps moving, so a steady stream of
//! jobs never starves it. The CPU budget's `backfill_max_running` (the `desktop` profile's 1)
//! applies the same limit at all times, so background work trickles on a shared machine.

use std::num::NonZeroUsize;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_core::admission::{DEFAULT_RETRY, MAX_RETRY, MIN_RETRY};
use ot_engine_core::{
    AudioSeconds, Class, ClassQueue, EngineError, FairnessKey, QueueConfig, Queued, RejectReason,
};
use tokio::sync::oneshot;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use crate::roles::Role;

/// Weight of the newest sample in the service-time EWMA (the core admission's value).
const EWMA_ALPHA: f64 = 0.3;

/// A queued call: runs the backend and sends the reply; skips the work when the caller left.
type Work = Box<dyn FnOnce() + Send + 'static>;

/// How often a worker held back by the throttle looks at the backlog again.
const THROTTLE_RECHECK: Duration = Duration::from_millis(50);

/// Whether the engine has audio work (ASR, diarization jobs) admitted and not finished.
pub trait AudioBacklog: Send + Sync + 'static {
    /// `true` while audio work is queued or running.
    fn audio_busy(&self) -> bool;
}

/// A process without audio work: backfill is never throttled.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct NoAudio;

impl AudioBacklog for NoAudio {
    fn audio_busy(&self) -> bool {
        false
    }
}

/// Sizing of every role's lane (`[text]`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LaneConfig {
    /// Calls each class may queue per role (`text.queue_size`).
    pub queue_size: usize,
    /// Calls each role runs at once (`text.workers`).
    pub workers: usize,
    /// Backfill's minimum share (`admission.backfill_min_share`).
    pub backfill_min_share: f64,
    /// Backfill calls a role runs at once whether or not audio work is in flight
    /// (`cpu.<profile>.backfill_max_running`); `None` throttles backfill only while it is.
    pub backfill_max_running: Option<NonZeroUsize>,
}

/// One role's queue and workers.
pub(crate) struct Lane {
    role: Role,
    queue: ClassQueue<Work>,
    workers: usize,
    service_s: Mutex<Option<f64>>,
    backlog: Arc<dyn AudioBacklog>,
    backfill_running: AtomicUsize,
    backfill_max_running: Option<NonZeroUsize>,
}

impl std::fmt::Debug for Lane {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Lane")
            .field("role", &self.role)
            .field("workers", &self.workers)
            .field("backfill_running", &self.backfill_running)
            .finish_non_exhaustive()
    }
}

impl Lane {
    /// A lane with `cfg.workers` workers spawned on the current runtime; they stop when `stop`
    /// is cancelled.
    pub(crate) fn start(
        role: Role,
        cfg: LaneConfig,
        backlog: Arc<dyn AudioBacklog>,
        stop: &CancellationToken,
    ) -> Arc<Self> {
        let lane = Arc::new(Self {
            role,
            queue: ClassQueue::new(&QueueConfig::new(cfg.queue_size, cfg.backfill_min_share)),
            workers: cfg.workers.max(1),
            service_s: Mutex::new(None),
            backlog,
            backfill_running: AtomicUsize::new(0),
            backfill_max_running: cfg.backfill_max_running,
        });
        for _ in 0..lane.workers {
            tokio::spawn(work(Arc::clone(&lane), stop.clone()));
        }
        lane
    }

    /// Calls waiting in `class`.
    #[must_use]
    pub(crate) fn depth(&self, class: Class) -> usize {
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
    pub(crate) async fn run<T: Send + 'static>(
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
            reason = "a call is at most 64 x 1,000,000 code points, far below f64's 2^53"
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

impl Lane {
    /// How many backfill calls may run now: one while audio work is in flight, the CPU
    /// budget's cap otherwise; `None` for no limit.
    fn backfill_limit(&self) -> Option<usize> {
        if self.backlog.audio_busy() {
            return Some(1);
        }
        self.backfill_max_running.map(NonZeroUsize::get)
    }

    /// The next call this worker may start: any, or, while a throttle holds (module docs),
    /// anything but a backfill call beyond the limit.
    async fn next(&self) -> Queued<Work> {
        loop {
            let Some(limit) = self.backfill_limit() else {
                return self.queue.pop().await;
            };
            let at_limit = self.backfill_running.load(Ordering::Acquire) >= limit;
            let allowed = |q: &Queued<Work>| q.class != Class::Backfill || !at_limit;
            if let Ok(q) =
                tokio::time::timeout(THROTTLE_RECHECK, self.queue.pop_where(allowed)).await
            {
                return q;
            }
        }
    }
}

async fn work(lane: Arc<Lane>, stop: CancellationToken) {
    loop {
        let queued = tokio::select! {
            () = stop.cancelled() => return,
            q = lane.next() => q,
        };
        let backfill = queued.class == Class::Backfill;
        if backfill {
            lane.backfill_running.fetch_add(1, Ordering::AcqRel);
        }
        let started = Instant::now();
        // A panicking backend drops the reply sender, which the caller reports as INTERNAL.
        if let Err(e) = tokio::task::spawn_blocking(queued.item).await {
            tracing::error!(role = %lane.role, error = %e, "a text backend panicked");
        }
        if backfill {
            lane.backfill_running.fetch_sub(1, Ordering::AcqRel);
        }
        lane.record(started.elapsed());
    }
}
