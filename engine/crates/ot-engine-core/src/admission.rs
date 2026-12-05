//! Admission: the audio-second budget, device bytes, readiness, and the retry hint.
//!
//! Wave-1 plan §5.4. A request is charged its declared duration (or
//! `admission.unknown_duration_s`) when it is admitted, queued or running, and the charge is
//! corrected once the decoder knows the real duration. Over budget the caller gets
//! `RESOURCE_EXHAUSTED` with a retry hint: `(audio-seconds over budget) ÷ (EWMA of
//! audio-seconds completed per wall second)`, clamped to 250 ms – 60 s, and 1 s with no
//! completion history. Not ready or draining: `UNAVAILABLE`.
//!
//! A single request larger than the whole budget is admitted when nothing else is in flight,
//! so a long recording runs alone instead of never.
//!
//! The budget is released when the job's [`Permit`] **and** every [`PermitHold`] handed to an
//! uninterruptible GPU unit are dropped (§7.5): a job cancelled inside such a unit ends its
//! stream at once while its audio-seconds stay charged, shown by
//! `ot_engine_deferred_release_audio_seconds`, until the unit returns.

use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use tokio::time::Instant;

use crate::class::AudioSeconds;
use crate::error::EngineError;
use crate::job::JobSpec;
use crate::metrics::{EngineMetrics, ReasonLabels};
use crate::readiness::{Readiness, ReadyState};

/// Shortest retry hint.
pub const MIN_RETRY: Duration = Duration::from_millis(250);
/// Longest retry hint.
pub const MAX_RETRY: Duration = Duration::from_secs(60);
/// Retry hint before any job has completed.
pub const DEFAULT_RETRY: Duration = Duration::from_secs(1);
/// Weight of the newest sample in the completion-rate EWMA.
const EWMA_ALPHA: f64 = 0.3;

/// Why admission refused a request.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum RejectReason {
    /// The class queue is at `max_queue_size`.
    QueueFull,
    /// The audio-second budget is spent.
    AudioBudget,
    /// Not enough device memory for the request.
    DeviceBytes,
    /// The engine is starting or faulted.
    NotReady,
    /// The engine is draining for shutdown.
    Draining,
}

impl RejectReason {
    /// Every value.
    pub const ALL: &'static [Self] = &[
        Self::QueueFull,
        Self::AudioBudget,
        Self::DeviceBytes,
        Self::NotReady,
        Self::Draining,
    ];

    /// The label value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::QueueFull => "queue_full",
            Self::AudioBudget => "audio_budget",
            Self::DeviceBytes => "device_bytes",
            Self::NotReady => "not_ready",
            Self::Draining => "draining",
        }
    }
}

impl fmt::Display for RejectReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// A refused request.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
#[error("admission refused the request ({reason}); retry after {retry_after:?}")]
pub struct Rejection {
    /// Why.
    pub reason: RejectReason,
    /// When a retry may succeed.
    pub retry_after: Duration,
}

impl From<Rejection> for EngineError {
    fn from(r: Rejection) -> Self {
        match r.reason {
            RejectReason::NotReady => Self::Unavailable("the engine is not ready".into()),
            RejectReason::Draining => Self::Unavailable("the engine is draining".into()),
            reason => Self::ResourceExhausted {
                reason,
                retry_after: r.retry_after,
            },
        }
    }
}

/// Free device memory as admission sees it. `ot-engine-gpu` implements this over its VRAM
/// governor (`Governor::snapshot()`); until a device arena exists, [`NoDeviceArena`] is used.
pub trait DeviceCapacity: Send + Sync + 'static {
    /// Bytes a new request may still reserve; `None` when there is nothing to reserve against.
    fn available_bytes(&self) -> Option<u64>;
}

/// No device arena: device bytes are never the limit.
#[derive(Debug, Clone, Copy, Default)]
pub struct NoDeviceArena;

impl DeviceCapacity for NoDeviceArena {
    fn available_bytes(&self) -> Option<u64> {
        None
    }
}

/// The budget (from `[admission]`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct AdmissionLimits {
    /// `admission.max_audio_seconds_in_flight`.
    pub max_audio_seconds_in_flight: f64,
    /// `admission.unknown_duration_s`: charged when a request declares no duration.
    pub unknown_duration_s: f64,
}

/// What admission holds now.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct AdmissionSnapshot {
    /// Audio-seconds charged and not released.
    pub inflight_audio_s: f64,
    /// Of those, the part held only by uninterruptible units of ended jobs.
    pub deferred_audio_s: f64,
    /// The budget.
    pub max_audio_s: f64,
    /// Audio-seconds a new request could still be charged.
    pub free_audio_s: f64,
    /// EWMA of audio-seconds completed per wall second; `None` before the first completion.
    pub completion_rate: Option<f64>,
}

#[derive(Debug, Default)]
struct State {
    inflight: f64,
    deferred: f64,
    rate: Option<f64>,
    last_completion: Option<Instant>,
}

struct Inner {
    limits: AdmissionLimits,
    readiness: Readiness,
    device: Arc<dyn DeviceCapacity>,
    metrics: Arc<EngineMetrics>,
    state: Mutex<State>,
}

impl Inner {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn publish(&self, st: &State) {
        self.metrics.inflight_audio_seconds.set(st.inflight);
        self.metrics.deferred_release_audio_seconds.set(st.deferred);
    }

    fn hint(st: &State, over: f64) -> Duration {
        match st.rate {
            Some(rate) if rate > 0.0 => Duration::from_secs_f64(
                (over / rate).clamp(MIN_RETRY.as_secs_f64(), MAX_RETRY.as_secs_f64()),
            ),
            _ => DEFAULT_RETRY,
        }
    }
}

/// The admission controller. Cheap to clone.
#[derive(Clone)]
pub struct Admission {
    inner: Arc<Inner>,
}

impl fmt::Debug for Admission {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Admission")
            .field("limits", &self.inner.limits)
            .finish_non_exhaustive()
    }
}

impl Admission {
    /// A controller over `limits`, gated by `readiness`.
    #[must_use]
    pub fn new(
        limits: AdmissionLimits,
        readiness: Readiness,
        device: Arc<dyn DeviceCapacity>,
        metrics: Arc<EngineMetrics>,
    ) -> Self {
        Self {
            inner: Arc::new(Inner {
                limits,
                readiness,
                device,
                metrics,
                state: Mutex::new(State::default()),
            }),
        }
    }

    /// The audio-seconds `spec` is charged at admission.
    #[must_use]
    pub fn cost_of(&self, spec: &JobSpec) -> f64 {
        spec.declared_duration.map_or(
            self.inner.limits.unknown_duration_s,
            AudioSeconds::sanitized,
        )
    }

    /// Admits `spec`, or says why not. Counts every refusal in
    /// `ot_engine_admission_rejections_total{reason}`.
    ///
    /// # Errors
    ///
    /// A [`Rejection`] when the engine is not ready or draining, when device bytes are short,
    /// or when the audio-second budget is spent.
    pub fn try_admit(&self, spec: &JobSpec) -> Result<Permit, Rejection> {
        let r = self.admit(spec);
        if let Err(rej) = &r {
            self.record_rejection(rej.reason);
        }
        r
    }

    fn admit(&self, spec: &JobSpec) -> Result<Permit, Rejection> {
        match self.inner.readiness.state() {
            ReadyState::Ready => {}
            ReadyState::Draining => return Err(self.rejection(RejectReason::Draining, 0.0)),
            ReadyState::Starting | ReadyState::Faulted(_) => {
                return Err(self.rejection(RejectReason::NotReady, 0.0));
            }
        }
        if spec.device_bytes > 0
            && self
                .inner
                .device
                .available_bytes()
                .is_some_and(|free| free < spec.device_bytes)
        {
            return Err(self.rejection(RejectReason::DeviceBytes, 0.0));
        }
        let cost = self.cost_of(spec);
        let mut st = self.inner.lock();
        let max = self.inner.limits.max_audio_seconds_in_flight;
        if st.inflight > 0.0 && st.inflight + cost > max {
            let over = st.inflight + cost - max;
            return Err(Rejection {
                reason: RejectReason::AudioBudget,
                retry_after: Inner::hint(&st, over),
            });
        }
        st.inflight += cost;
        if st.last_completion.is_none() {
            st.last_completion = Some(Instant::now());
        }
        self.inner.publish(&st);
        drop(st);
        Ok(Permit {
            hold: PermitHold(Arc::new(PermitInner {
                adm: Arc::clone(&self.inner),
                state: Mutex::new(PermitState {
                    charged: cost,
                    deferred: false,
                    completed: false,
                }),
            })),
        })
    }

    /// A refusal with the retry hint for `over` audio-seconds (a full queue uses the request's
    /// own cost: one job of that size has to finish first).
    #[must_use]
    pub fn rejection(&self, reason: RejectReason, over: f64) -> Rejection {
        let st = self.inner.lock();
        Rejection {
            reason,
            retry_after: Inner::hint(&st, over),
        }
    }

    /// Counts a refusal decided outside [`Self::try_admit`] (a full class queue).
    pub fn record_rejection(&self, reason: RejectReason) {
        self.inner
            .metrics
            .admission_rejections
            .get_or_create(&ReasonLabels { reason })
            .inc();
    }

    /// What admission holds now.
    #[must_use]
    pub fn snapshot(&self) -> AdmissionSnapshot {
        let st = self.inner.lock();
        let max = self.inner.limits.max_audio_seconds_in_flight;
        AdmissionSnapshot {
            inflight_audio_s: st.inflight,
            deferred_audio_s: st.deferred,
            max_audio_s: max,
            free_audio_s: (max - st.inflight).max(0.0),
            completion_rate: st.rate,
        }
    }
}

#[derive(Debug)]
struct PermitState {
    charged: f64,
    deferred: bool,
    completed: bool,
}

struct PermitInner {
    adm: Arc<Inner>,
    state: Mutex<PermitState>,
}

impl PermitInner {
    fn lock(&self) -> MutexGuard<'_, PermitState> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Drop for PermitInner {
    fn drop(&mut self) {
        let p = self.lock();
        let (charged, deferred, completed) = (p.charged, p.deferred, p.completed);
        drop(p);
        let mut st = self.adm.lock();
        st.inflight = (st.inflight - charged).max(0.0);
        if deferred {
            st.deferred = (st.deferred - charged).max(0.0);
        }
        if completed {
            let now = Instant::now();
            let since = st.last_completion.map_or(Duration::ZERO, |t| now - t);
            let sample = charged / since.as_secs_f64().max(0.001);
            st.rate = Some(
                st.rate
                    .map_or(sample, |r| EWMA_ALPHA.mul_add(sample - r, r)),
            );
            st.last_completion = Some(now);
        }
        self.adm.publish(&st);
    }
}

/// A share of an admitted job's budget. While any hold exists, the job's audio-seconds stay
/// charged. Cheap to clone; give one to every unit that must finish even after a cancel.
#[derive(Clone)]
pub struct PermitHold(Arc<PermitInner>);

impl fmt::Debug for PermitHold {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("PermitHold")
            .field("state", &*self.0.lock())
            .finish()
    }
}

impl PermitHold {
    /// Replaces the charged duration with the decoded one.
    pub fn correct(&self, actual: AudioSeconds) {
        let actual = actual.sanitized();
        let mut p = self.0.lock();
        let delta = actual - p.charged;
        p.charged = actual;
        let deferred = p.deferred;
        drop(p);
        let mut st = self.0.adm.lock();
        st.inflight = (st.inflight + delta).max(0.0);
        if deferred {
            st.deferred = (st.deferred + delta).max(0.0);
        }
        self.0.adm.publish(&st);
    }

    /// Audio-seconds charged now.
    #[must_use]
    pub fn charged(&self) -> AudioSeconds {
        AudioSeconds(self.0.lock().charged)
    }
}

/// An admitted job's budget. Dropping it releases the budget, unless a [`PermitHold`] is still
/// out, in which case the release is deferred to the last hold.
pub struct Permit {
    hold: PermitHold,
}

impl fmt::Debug for Permit {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Permit").field("hold", &self.hold).finish()
    }
}

impl Permit {
    /// A hold for a GPU unit that cannot be interrupted: the budget is released when both this
    /// permit and the hold are gone (§7.5).
    #[must_use]
    pub fn defer_release(&self) -> PermitHold {
        self.hold.clone()
    }

    /// Marks the job as completed, so its release feeds the throughput EWMA behind the retry
    /// hint. A cancelled or failed job does not count as throughput.
    pub fn mark_completed(&self) {
        self.hold.0.lock().completed = true;
    }
}

impl Drop for Permit {
    fn drop(&mut self) {
        // While `self.hold` is alive the inner value cannot drop, so the count only falls; a
        // hold dropped between the check and the flag is reconciled by `PermitInner::drop`.
        if Arc::strong_count(&self.hold.0) > 1 {
            let mut p = self.hold.0.lock();
            p.deferred = true;
            let charged = p.charged;
            drop(p);
            let mut st = self.hold.0.adm.lock();
            st.deferred += charged;
            self.hold.0.adm.publish(&st);
        }
    }
}
