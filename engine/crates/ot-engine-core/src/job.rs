//! Job identity and the per-job context every stage receives.

use std::fmt;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use tokio::sync::watch;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use crate::admission::{Permit, PermitHold};
use crate::class::{AudioSeconds, Class, FairnessKey};
use crate::stage::StageName;
use crate::transfer::{Direction, HostMemory};

/// A job's id: the Celery task id, so a redelivered task reattaches instead of re-running.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct JobId(pub uuid::Uuid);

impl fmt::Display for JobId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

/// What admission and the queue need to know about a request.
#[derive(Debug, Clone, PartialEq)]
pub struct JobSpec {
    /// Idempotency key.
    pub id: JobId,
    /// The media file's public UUID; logs and `Forget` only.
    pub file_ref: uuid::Uuid,
    /// Admission class.
    pub class: Class,
    /// Round-robin key inside the class.
    pub fairness: FairnessKey,
    /// Duration the client declared; `None` charges `admission.unknown_duration_s`.
    pub declared_duration: Option<AudioSeconds>,
    /// Hard stop, from acceptance.
    pub deadline: Duration,
    /// Device bytes the job reserves (0 until a device arena exists).
    pub device_bytes: u64,
}

/// One progress report: a stage and how far it is.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Progress {
    /// The stage reporting.
    pub stage: StageName,
    /// 0.0–1.0 inside that stage.
    pub fraction: f32,
}

/// The least time between two progress events of one job.
pub(crate) const PROGRESS_INTERVAL: Duration = Duration::from_secs(1);

/// Reports progress: rate-limited to one event per `PROGRESS_INTERVAL` and lossy (a report
/// inside the interval is dropped; the next one after it carries the newer value).
#[derive(Debug, Clone)]
pub struct ProgressTx {
    tx: Arc<watch::Sender<Option<Progress>>>,
    last: Arc<Mutex<Option<Instant>>>,
}

impl ProgressTx {
    /// A sender and the receiver the job's subscribers read.
    #[must_use]
    pub(crate) fn channel() -> (Self, watch::Receiver<Option<Progress>>) {
        let (tx, rx) = watch::channel(None);
        (
            Self {
                tx: Arc::new(tx),
                last: Arc::new(Mutex::new(None)),
            },
            rx,
        )
    }

    /// Publishes `fraction` of `stage` unless the last event is younger than the interval.
    pub fn report(&self, stage: StageName, fraction: f32) {
        let now = Instant::now();
        let mut last = self.last.lock().unwrap_or_else(PoisonError::into_inner);
        if last.is_some_and(|t| now - t < PROGRESS_INTERVAL) {
            return;
        }
        *last = Some(now);
        self.tx.send_replace(Some(Progress {
            stage,
            fraction: fraction.clamp(0.0, 1.0),
        }));
    }
}

/// Per-job transfer totals (`StageTimings.transfer`).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct TransferTotals {
    /// Host-to-device bytes we issued.
    pub h2d_bytes: u64,
    /// Device-to-host bytes.
    pub d2h_bytes: u64,
    /// Copies issued.
    pub pcie_copies: u64,
    /// Host-to-device bytes issued inside third-party crates.
    pub upstream_h2d_bytes: u64,
}

/// Per-job decode facts (`StageTimings.decode`).
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct DecodeFacts {
    /// Seconds from job start to the first decoded audio.
    pub first_audio_s: f64,
    /// Source bytes read.
    pub bytes_read: u64,
    /// Size of the source object.
    pub object_bytes: u64,
}

/// Everything measured about one job, as it travels in `JobResult.stage_timings`.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct StageTimings {
    /// Seconds per stage that ran (summed over its runs).
    pub seconds: Vec<(StageName, f64)>,
    /// PCIe traffic.
    pub transfer: TransferTotals,
    /// Decode facts.
    pub decode: DecodeFacts,
}

/// Stage timings and transfer totals of one job. Shared by every stage of the job.
#[derive(Debug, Default)]
pub struct JobMeter {
    seconds: Mutex<[Option<f64>; StageName::ALL.len()]>,
    h2d: AtomicU64,
    d2h: AtomicU64,
    copies: AtomicU64,
    upstream_h2d: AtomicU64,
    decode: Mutex<DecodeFacts>,
}

impl JobMeter {
    fn seconds(&self) -> MutexGuard<'_, [Option<f64>; StageName::ALL.len()]> {
        self.seconds.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Adds `seconds` to `stage`.
    pub fn add_stage(&self, stage: StageName, seconds: f64) {
        let mut s = self.seconds();
        let slot = &mut s[stage.index()];
        *slot = Some(slot.unwrap_or(0.0) + seconds);
    }

    pub(crate) fn add_transfer(&self, dir: Direction, bytes: u64, mem: HostMemory) {
        match dir {
            Direction::H2d => {
                self.h2d.fetch_add(bytes, Ordering::Relaxed);
                if mem == HostMemory::Upstream {
                    self.upstream_h2d.fetch_add(bytes, Ordering::Relaxed);
                }
            }
            Direction::D2h => {
                self.d2h.fetch_add(bytes, Ordering::Relaxed);
            }
        }
        self.copies.fetch_add(1, Ordering::Relaxed);
    }

    /// Records the decoder's facts.
    pub fn set_decode(&self, facts: DecodeFacts) {
        *self.decode.lock().unwrap_or_else(PoisonError::into_inner) = facts;
    }

    /// The numbers so far.
    #[must_use]
    pub fn snapshot(&self) -> StageTimings {
        let seconds = StageName::ALL
            .iter()
            .zip(self.seconds().iter())
            .filter_map(|(name, s)| s.map(|s| (*name, s)))
            .collect();
        StageTimings {
            seconds,
            transfer: TransferTotals {
                h2d_bytes: self.h2d.load(Ordering::Relaxed),
                d2h_bytes: self.d2h.load(Ordering::Relaxed),
                pcie_copies: self.copies.load(Ordering::Relaxed),
                upstream_h2d_bytes: self.upstream_h2d.load(Ordering::Relaxed),
            },
            decode: *self.decode.lock().unwrap_or_else(PoisonError::into_inner),
        }
    }
}

/// Everything a stage needs about its job. Cheap to clone.
///
/// Every clone shares the job's admission budget: the audio-seconds are released only after
/// the job has ended and the last `JobCtx` (or [`PermitHold`]) is dropped.
#[derive(Debug, Clone)]
pub struct JobCtx {
    /// The job.
    pub id: JobId,
    /// The media file; logs only.
    pub file_ref: uuid::Uuid,
    /// Admission class.
    pub class: Class,
    /// Round-robin key.
    pub fairness: FairnessKey,
    /// Fired by `Cancel`, a deadline, a drain timeout or a fault.
    pub cancel: CancellationToken,
    /// Hard stop (a tokio `Instant`, so tests run on a paused clock; `into_std()` converts).
    pub deadline: Instant,
    /// Progress reports (rate-limited, lossy).
    pub progress: ProgressTx,
    /// Stage timings and transfer totals of this job.
    pub meter: Arc<JobMeter>,
    /// The job's tracing span: the one current where the job was admitted. Each stage run is a
    /// child of it, so a request's trace reaches the stages.
    pub span: tracing::Span,
    hold: PermitHold,
}

impl JobCtx {
    /// The context of an admitted job, and the receiver of its progress reports.
    ///
    /// The job's span is the current span of the caller (`tracing::Span::current()`).
    ///
    /// The job registry builds one per job; a caller that runs a pipeline directly (the
    /// `Embed` RPC) builds its own from the permit admission gave it.
    #[must_use]
    pub fn new(
        spec: &JobSpec,
        permit: &Permit,
        cancel: CancellationToken,
        deadline: Instant,
    ) -> (Self, watch::Receiver<Option<Progress>>) {
        let (progress, rx) = ProgressTx::channel();
        let ctx = Self {
            id: spec.id,
            file_ref: spec.file_ref,
            class: spec.class,
            fairness: spec.fairness,
            cancel,
            deadline,
            progress,
            meter: Arc::new(JobMeter::default()),
            span: tracing::Span::current(),
            hold: permit.defer_release(),
        };
        (ctx, rx)
    }

    /// A hold for a GPU unit that cannot be interrupted: the job's audio-seconds stay charged
    /// until the unit drops it, even if the job was cancelled meanwhile.
    #[must_use]
    pub fn defer_release(&self) -> PermitHold {
        self.hold.clone()
    }

    /// Replaces the charged duration with the decoded one (the decode stage calls this once it
    /// knows).
    pub fn correct_duration(&self, actual: AudioSeconds) {
        self.hold.correct(actual);
    }
}
