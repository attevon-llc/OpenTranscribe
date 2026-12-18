//! Fairness between jobs (`rotation.rs`).
//!
//! scriptrs serves requests oldest first, so the unit of fairness is the slice. A job's slices
//! wait in its own backlog and enter the runner queue a few at a time: at most
//! `slices_in_flight_per_job` of them are queued or on the device. The runner's class queue then
//! decides the order (class, the backfill share, round-robin over the fairness key, FIFO inside
//! a key), so a thirty-second clip waits behind at most the slices already on the device, never
//! behind the four hours of a long file. A finished slice calls [`Feed::pump`], which is the
//! wake-up of a job parked behind its cap or behind a full queue: no timer, no polling.
//!
//! Live re-decode windows enter here as class `Live`.

use std::collections::{HashMap, VecDeque};
use std::ops::Range;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError, Weak};

use ot_engine_core::job::JobId;
use ot_engine_core::{AudioSeconds, Class, FairnessKey};
use ot_engine_gpu::batcher::Submission as QueueItem;
use ot_engine_gpu::runner::{RunnerHandle, SubmitError};
use ot_engine_gpu::{ModelId, ModelRegistry, WorkGuard};
use tokio_util::sync::CancellationToken;

use crate::PcmRead;
use crate::backend::WindowSink;
use crate::parakeet::words::SegmentRules;
use crate::types::WindowSpec;

/// Samples per second.
const RATE: f64 = 16_000.0;

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// What every slice of one job shares.
pub(crate) struct SliceJob {
    /// The job.
    pub id: JobId,
    /// The spool; read one slice at a time as each is dispatched.
    pub pcm: Arc<dyn PcmRead>,
    /// Where the job's window results go.
    pub sink: WindowSink,
    /// Fired when the job is cancelled.
    pub cancel: CancellationToken,
    /// Admission class.
    pub class: Class,
    /// Round-robin key.
    pub fairness: FairnessKey,
    /// The model's timing offset, ms; applied once, in the result path.
    pub offset_ms: i32,
    /// How words group into segments.
    pub segments: SegmentRules,
    backlog: Mutex<VecDeque<WindowSpec>>,
    outstanding: AtomicU32,
}

impl std::fmt::Debug for SliceJob {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SliceJob")
            .field("id", &self.id)
            .field("class", &self.class)
            .finish_non_exhaustive()
    }
}

impl SliceJob {
    /// A job with no slices yet.
    #[must_use]
    pub(crate) fn new(
        id: JobId,
        pcm: Arc<dyn PcmRead>,
        sink: WindowSink,
        ctx: &ot_engine_core::JobCtx,
        offset_ms: i32,
    ) -> Self {
        Self {
            id,
            pcm,
            sink,
            cancel: ctx.cancel.clone(),
            class: ctx.class,
            fairness: ctx.fairness,
            offset_ms,
            segments: SegmentRules::default(),
            backlog: Mutex::new(VecDeque::new()),
            outstanding: AtomicU32::new(0),
        }
    }

    /// Slices of this job in the runner's queue or on the device.
    #[must_use]
    pub(crate) fn outstanding(&self) -> u32 {
        self.outstanding.load(Ordering::Acquire)
    }
}

/// One slice, queued or running. Dropping it frees its place under the job's cap.
pub(crate) struct Slice {
    /// Its job.
    pub job: Arc<SliceJob>,
    /// The slice: one span of the job's audio.
    pub spec: WindowSpec,
    /// Keeps the model resident while the slice waits.
    _guard: WorkGuard,
}

impl Slice {
    /// The slice's audio range.
    #[must_use]
    pub(crate) fn span(&self) -> Option<Range<u64>> {
        self.spec.spans.first().cloned()
    }
}

impl Drop for Slice {
    fn drop(&mut self) {
        self.job.outstanding.fetch_sub(1, Ordering::AcqRel);
    }
}

impl std::fmt::Debug for Slice {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Slice")
            .field("job", &self.job.id)
            .field("index", &self.spec.index)
            .finish_non_exhaustive()
    }
}

/// Moves jobs' slices from their backlogs into the runner's queue (module docs).
pub(crate) struct Feed {
    registry: ModelRegistry,
    model: ModelId,
    per_job: u32,
    handle: OnceLock<RunnerHandle<Slice, ()>>,
    waiting: Mutex<VecDeque<Arc<SliceJob>>>,
    jobs: Mutex<HashMap<JobId, Weak<SliceJob>>>,
}

impl std::fmt::Debug for Feed {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Feed")
            .field("waiting", &lock(&self.waiting).len())
            .finish_non_exhaustive()
    }
}

impl Feed {
    /// A feed of `model`'s runner, allowing `per_job` slices per job in flight.
    #[must_use]
    pub(crate) fn new(registry: ModelRegistry, model: ModelId, per_job: u32) -> Self {
        Self {
            registry,
            model,
            per_job: per_job.max(1),
            handle: OnceLock::new(),
            waiting: Mutex::new(VecDeque::new()),
            jobs: Mutex::new(HashMap::new()),
        }
    }

    /// Connects the feed to the runner it fills; later calls are ignored.
    pub(crate) fn attach(&self, handle: RunnerHandle<Slice, ()>) {
        let _ = self.handle.set(handle);
    }

    /// The live state of job `id`, or `make()` stored as it. A job's later submissions share
    /// its cap: the entry lives as long as any of its slices does.
    ///
    /// A cancelled entry is a run that has ended, whose slices are still queued until the runner
    /// drops them; a new run of the same id (a client's retry, which reuses the job id) gets a
    /// state of its own. Reusing the old one handed the retry's windows to a cancelled backlog
    /// and dropped its sink unanswered: "the recogniser stopped before every window was
    /// answered", UNAVAILABLE, 30 times in RR13 step 5d, and 24 batch files failed.
    pub(crate) fn job(&self, id: JobId, make: impl FnOnce() -> SliceJob) -> Arc<SliceJob> {
        let mut jobs = lock(&self.jobs);
        jobs.retain(|_, w| w.strong_count() > 0);
        if let Some(job) = jobs.get(&id).and_then(Weak::upgrade)
            && !job.cancel.is_cancelled()
        {
            return job;
        }
        let job = Arc::new(make());
        jobs.insert(id, Arc::downgrade(&job));
        job
    }

    /// Queues `windows` (slices, in order) behind the job's earlier ones and moves what fits
    /// into the runner.
    pub(crate) fn submit(&self, job: &Arc<SliceJob>, windows: Vec<WindowSpec>) {
        lock(&job.backlog).extend(windows);
        let mut waiting = lock(&self.waiting);
        if !waiting.iter().any(|j| Arc::ptr_eq(j, job)) {
            waiting.push_back(Arc::clone(job));
        }
        drop(waiting);
        self.pump();
    }

    /// Moves slices into the runner, one job at a time in arrival order, until each job is at
    /// its cap, out of slices, or the runner's queue refuses one. A cancelled job's backlog is
    /// dropped; when the runner has stopped every backlog is.
    pub(crate) fn pump(&self) {
        let Some(handle) = self.handle.get() else {
            return;
        };
        let mut waiting = lock(&self.waiting);
        let mut parked = VecDeque::new();
        while let Some(job) = waiting.pop_front() {
            match self.feed_job(handle, &job) {
                Fed::Empty => {}
                Fed::AtCap => parked.push_back(job),
                Fed::QueueFull => {
                    parked.push_back(job);
                    break;
                }
                Fed::Closed => {
                    lock(&job.backlog).clear();
                    for j in waiting.drain(..) {
                        lock(&j.backlog).clear();
                    }
                    break;
                }
            }
        }
        parked.append(&mut waiting);
        *waiting = parked;
    }

    fn feed_job(&self, handle: &RunnerHandle<Slice, ()>, job: &Arc<SliceJob>) -> Fed {
        let mut backlog = lock(&job.backlog);
        if job.cancel.is_cancelled() {
            backlog.clear();
        }
        while job.outstanding() < self.per_job {
            let Some(spec) = backlog.pop_front() else {
                return Fed::Empty;
            };
            let Ok(guard) = self.registry.work(&self.model) else {
                backlog.clear();
                return Fed::Closed;
            };
            let cost = AudioSeconds(spec.samples() as f64 / RATE);
            job.outstanding.fetch_add(1, Ordering::AcqRel);
            let slice = Slice {
                job: Arc::clone(job),
                spec,
                _guard: guard,
            };
            let item = QueueItem {
                class: job.class,
                fairness: job.fairness,
                cost,
                key: (),
                item: slice,
            };
            match handle.submit(item) {
                Ok(()) => {}
                Err(SubmitError::Busy(busy)) => {
                    backlog.push_front(unqueue(busy.item));
                    return Fed::QueueFull;
                }
                Err(SubmitError::Closed(slice)) => {
                    drop(slice);
                    return Fed::Closed;
                }
            }
        }
        if backlog.is_empty() {
            Fed::Empty
        } else {
            Fed::AtCap
        }
    }
}

/// The spec of a slice the runner refused; dropping the slice frees its place under the cap.
fn unqueue(slice: Slice) -> WindowSpec {
    slice.spec.clone()
}

enum Fed {
    Empty,
    AtCap,
    QueueFull,
    Closed,
}
