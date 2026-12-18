//! The executor on the model runner's thread, and the waiter threads behind it.
//!
//! The runner hands over one slice at a time, in the order the class queue chose. For each:
//!
//! 1. take an in-flight slot of its class ([`Slots`]): batch slices and live windows each have
//!    `max_slices_in_flight` of their own, so a live window never waits for a batch slice to
//!    finish, and while a live session is open batch has only `live_open_slices_in_flight`
//!    (scaled by the live control loop's share, never below one). The runner asks
//!    [`Slots::admits`] before it takes an item, so it never blocks on a batch slot while a
//!    live window waits behind it, and fewer batch slices in scriptrs leave fewer batch windows
//!    decoding beside a live window;
//! 2. take the model from the registry (loading it if it is not resident; its lease covers
//!    scriptrs' shape caches, so the unit's workspace is empty);
//! 3. read the slice's range from the spool into its own `Arc<[f32]>` and submit it to
//!    scriptrs' scheduler, which batches its 30 s windows with every other slice's. scriptrs
//!    serves requests oldest first, so a live window is submitted urgent (patch U18): it waits
//!    for the encoder launch on the device, not for the windows of a batch slice queued before
//!    it, and no batch window starts while it decodes. That launch cannot be interrupted, so
//!    while a live session is open every submission first caps batch launches at
//!    `live_open_launch_windows` windows ([`LaunchCap`], patch U20), and the first one after the
//!    session closes lifts the cap;
//! 4. hand the pending result to a waiter, which blocks in `PendingTranscription::wait`,
//!    builds the words, applies the calibration once and sends the window result.
//!
//! A cancelled job's queued slices are dropped before step 2; one already on the device finishes
//! and its result is discarded (the latency of a cancel is that batch).

use std::num::NonZeroU32;
use std::sync::mpsc::{Receiver, SyncSender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_core::Class;
use ot_engine_core::metrics::{
    EngineMetrics, ModelClassLabels, ModelLabel, ModelOp, ModelOpLabels,
};
use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::runner::Gate;
use ot_engine_gpu::{LoadedModel, ModelHandle, ModelId, ModelRegistry, UnitError};

use crate::backend::{WindowFailure, WindowOutcome};
use crate::calibration::finish_segments;
use crate::error::AsrError;
use crate::parakeet::rotation::{Feed, Slice};
use crate::parakeet::scheduler::{PendingSlice, SliceError, SliceScheduler};
use crate::parakeet::words::{Token, mean_confidence, segments_from_words, words_from_tokens};
use crate::types::{WindowResult, WindowStats};

/// Samples per second.
const RATE: f64 = 16_000.0;

/// Mel features per frame of the Parakeet front end (`FrontendSpec::feature_size`).
pub(crate) const MEL_BINS: u64 = 128;

/// Samples per mel frame (`MEL_HOP_SAMPLES`).
const MEL_HOP: u64 = 160;

/// Bytes the host reads back per token: its id and its duration, both 32-bit.
pub(crate) const TOKEN_RECORD_BYTES: u64 = 8;

/// How long a load that the registry asks to wait is retried before the slice fails.
const LOAD_RETRY_CAP: Duration = Duration::from_secs(1);

/// The longest an executor waits for a permit without looking at its job's cancel flag again.
const PERMIT_POLL: Duration = Duration::from_secs(1);

/// The scheduler of the model the registry has loaded.
pub(crate) struct LoadedParakeet {
    /// scriptrs' scheduler, shared by every job.
    pub scheduler: Arc<dyn SliceScheduler>,
}

impl std::fmt::Debug for LoadedParakeet {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LoadedParakeet").finish_non_exhaustive()
    }
}

impl LoadedModel for LoadedParakeet {
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Slices on the device now, by kind.
#[derive(Debug, Default, Clone, Copy)]
struct InFlight {
    batch: u32,
    live: u32,
}

/// The in-flight bounds of the backend, per kind of work (module docs, step 1).
pub(crate) struct Slots {
    state: Mutex<InFlight>,
    freed: Condvar,
    max: u32,
    live_open_batch: u32,
    gate: Arc<Gate>,
    on_free: OnceLock<Box<dyn Fn() + Send + Sync>>,
}

impl std::fmt::Debug for Slots {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Slots")
            .field("in_flight", &*lock(&self.state))
            .field("max", &self.max)
            .finish_non_exhaustive()
    }
}

impl Slots {
    /// `max` batch slices and `max` live windows; `live_open_batch` batch slices while `gate`
    /// is open.
    #[must_use]
    pub(crate) fn new(max: u32, live_open_batch: u32, gate: Arc<Gate>) -> Arc<Self> {
        Arc::new(Self {
            state: Mutex::new(InFlight::default()),
            freed: Condvar::new(),
            max: max.max(1),
            live_open_batch: live_open_batch.max(1),
            gate,
            on_free: OnceLock::new(),
        })
    }

    /// Called after every slot is given back (the runner's wake); later calls are ignored.
    pub(crate) fn on_free(&self, f: impl Fn() + Send + Sync + 'static) {
        let _ = self.on_free.set(Box::new(f));
    }

    /// Batch slices allowed on the device now.
    fn batch_limit(&self) -> u32 {
        if self.gate.live_open() {
            self.gate
                .live_share()
                .of(self.live_open_batch)
                .min(self.max)
        } else {
            self.max
        }
    }

    fn has_room(&self, now: InFlight, class: Class) -> bool {
        if class == Class::Live {
            now.live < self.max
        } else {
            now.batch < self.batch_limit()
        }
    }

    /// Whether a slice of `class` would get a slot now.
    #[must_use]
    pub(crate) fn admits(&self, class: Class) -> bool {
        self.has_room(*lock(&self.state), class)
    }

    /// A slot for a slice of `class`, waiting until one is free; `None` when `stop()` turns true
    /// while waiting. The runner only hands over slices [`Self::admits`], so this waits only for
    /// a gate that closed in between.
    pub(crate) fn acquire(
        self: &Arc<Self>,
        class: Class,
        stop: impl Fn() -> bool,
    ) -> Option<Permit> {
        let live = class == Class::Live;
        let mut now = lock(&self.state);
        loop {
            if stop() {
                return None;
            }
            if self.has_room(*now, class) {
                if live {
                    now.live += 1;
                } else {
                    now.batch += 1;
                }
                return Some(Permit {
                    slots: Arc::clone(self),
                    live,
                    group: now.batch + now.live,
                });
            }
            now = self
                .freed
                .wait_timeout(now, PERMIT_POLL)
                .map_or_else(|e| e.into_inner().0, |(g, _)| g);
        }
    }
}

/// One in-flight slot; released on drop.
#[derive(Debug)]
pub(crate) struct Permit {
    slots: Arc<Slots>,
    live: bool,
    group: u32,
}

impl Permit {
    /// Slices on the device, this one included, when it was taken: its launch group.
    #[must_use]
    pub(crate) fn group(&self) -> u32 {
        self.group
    }
}

impl Drop for Permit {
    fn drop(&mut self) {
        {
            let mut now = lock(&self.slots.state);
            if self.live {
                now.live = now.live.saturating_sub(1);
            } else {
                now.batch = now.batch.saturating_sub(1);
            }
        }
        self.slots.freed.notify_all();
        if let Some(wake) = self.slots.on_free.get() {
            wake();
        }
    }
}

/// The cap on batch encoder launches: `live_open_launch_windows` while a live session is open,
/// none otherwise (module docs, step 3).
#[derive(Debug)]
pub(crate) struct LaunchCap {
    gate: Arc<Gate>,
    windows: NonZeroU32,
}

impl LaunchCap {
    /// `windows` per batch launch while `gate` is open; zero is read as one.
    #[must_use]
    pub(crate) fn new(windows: u32, gate: Arc<Gate>) -> Self {
        Self {
            gate,
            windows: NonZeroU32::new(windows).unwrap_or(NonZeroU32::MIN),
        }
    }

    /// The cap in force now.
    #[must_use]
    pub(crate) fn now(&self) -> Option<NonZeroU32> {
        self.gate.live_open().then_some(self.windows)
    }
}

/// A slice on the device, waiting for its tokens.
pub(crate) struct Dispatched {
    pending: Box<dyn PendingSlice>,
    slice: Slice,
    // Held until the result is sent: the model stays resident and the slot stays taken.
    _handle: ModelHandle,
    _permit: Permit,
    queued: Duration,
    started: Instant,
}

impl std::fmt::Debug for Dispatched {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Dispatched")
            .field("queued", &self.queued)
            .finish_non_exhaustive()
    }
}

/// Where a dispatched slice is counted: its class's wait in the runner
/// (`ot_engine_model_queue_seconds{model,class}`) and its launch group, the slices on the device
/// with it (`ot_engine_model_batch_size{model,op="slice"}`, with the exec and inference counts).
/// A model with no `model` label is not counted rather than recorded under a free string.
#[derive(Debug, Clone)]
pub(crate) struct SliceMeter {
    metrics: Arc<EngineMetrics>,
    model: Option<ModelLabel>,
}

impl SliceMeter {
    /// The meter of the model whose engine id is `engine_id`.
    #[must_use]
    pub(crate) fn new(engine_id: &str, metrics: Arc<EngineMetrics>) -> Self {
        Self {
            metrics,
            model: ModelLabel::from_id(engine_id),
        }
    }

    fn dispatched(&self, class: Class, queued: Duration, group: u32) {
        let Some(model) = self.model else { return };
        let m = &self.metrics;
        m.model_queue_seconds
            .get_or_create(&ModelClassLabels { model, class })
            .observe(queued.as_secs_f64());
        let labels = ModelOpLabels {
            model,
            op: ModelOp::Slice,
        };
        m.model_batch_size
            .get_or_create(&labels)
            .observe(f64::from(group));
        m.model_exec_count.get_or_create(&labels).inc();
        m.model_inference_count.get_or_create(&labels).inc();
    }
}

/// Everything the runner thread's closure needs.
pub(crate) struct Executor {
    /// Where each dispatched slice is counted.
    pub meter: SliceMeter,
    /// The registry the model is loaded through.
    pub registry: ModelRegistry,
    /// The model's id.
    pub model: ModelId,
    /// The feed that refills the runner's queue.
    pub feed: Arc<Feed>,
    /// The in-flight bounds.
    pub slots: Arc<Slots>,
    /// The cap on batch launches, set before every submission.
    pub launch_cap: LaunchCap,
    /// To the waiter threads; bounded by the number of slots.
    pub waiters: SyncSender<Dispatched>,
}

impl std::fmt::Debug for Executor {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Executor")
            .field("model", &self.model)
            .finish_non_exhaustive()
    }
}

impl Executor {
    /// Runs one batch (always one slice: scriptrs' scheduler is the batcher, see the module
    /// docs of [`crate::parakeet`]).
    pub(crate) fn run(&self, batch: Batch<Slice, ()>) {
        for item in batch.items {
            self.dispatch(item.item, item.queued);
        }
        self.feed.pump();
    }

    fn dispatch(&self, slice: Slice, queued: Duration) {
        let job = Arc::clone(&slice.job);
        let Some(permit) = self.slots.acquire(job.class, || job.cancel.is_cancelled()) else {
            return;
        };
        let started = Instant::now();
        self.meter.dispatched(job.class, queued, permit.group());
        match self.submit(&slice, queued, started) {
            Ok((pending, handle)) => {
                let dispatched = Dispatched {
                    pending,
                    slice,
                    _handle: handle,
                    _permit: permit,
                    queued,
                    started,
                };
                if self.waiters.send(dispatched).is_err() {
                    tracing::error!("the Parakeet waiters stopped; a slice is dropped");
                }
            }
            Err(error) => fail(&slice, error),
        }
    }

    fn submit(
        &self,
        slice: &Slice,
        queued: Duration,
        started: Instant,
    ) -> Result<(Box<dyn PendingSlice>, ModelHandle), AsrError> {
        let span = slice
            .span()
            .ok_or_else(|| AsrError::Backend("a slice with no span".into()))?;
        let handle = self.acquire(started - queued)?;
        let audio = read_slice(slice, span)?;
        // A live window jumps the batch slices already in scriptrs (step 3 of the module docs).
        let urgent = slice.job.class == Class::Live;
        let cap = self.launch_cap.now();
        let pending = self
            .registry
            .run_unit(&handle, 1, |model, _workspace| {
                let loaded = model
                    .as_any()
                    .downcast_ref::<LoadedParakeet>()
                    .ok_or_else(|| UnitError::Failed("the model is not a Parakeet".to_owned()))?;
                // set on every submission: a reloaded model starts with no cap
                loaded.scheduler.cap_batch_launch(cap);
                loaded
                    .scheduler
                    .submit(Arc::clone(&audio), urgent)
                    .map_err(|e| match e {
                        SliceError::Oom(_) => UnitError::OutOfMemory,
                        SliceError::Failed(m) => UnitError::Failed(m),
                    })
            })
            .map_err(|e| match e {
                ot_engine_gpu::RunError::Failed(m) => AsrError::Backend(m),
                ot_engine_gpu::RunError::Registry(r) => r.into(),
            })?;
        Ok((pending, handle))
    }

    /// The model, loading it if it is absent; a load that has to wait is asked again after the
    /// registry's hint until the registry gives up (`admission.load_wait_s`).
    fn acquire(&self, waiting_since: Instant) -> Result<ModelHandle, AsrError> {
        self.registry
            .acquire_waiting(&self.model, waiting_since, LOAD_RETRY_CAP)
            .map_err(AsrError::from)
    }
}

/// The slice's samples as a fresh `Arc<[f32]>`: the one host copy of the slice.
fn read_slice(slice: &Slice, span: std::ops::Range<u64>) -> Result<Arc<[f32]>, AsrError> {
    let len = usize::try_from(span.end.saturating_sub(span.start))
        .map_err(|_| AsrError::Backend("a slice longer than the address space".into()))?;
    let mut buf = vec![0.0f32; len];
    slice.job.pcm.read_f32(span, &mut buf)?;
    Ok(Arc::from(buf))
}

fn send(slice: &Slice, outcome: WindowOutcome) {
    if slice.job.cancel.is_cancelled() {
        return;
    }
    if slice.job.sink.blocking_send(outcome).is_err() {
        tracing::debug!(job = %slice.job.id, "the job's window receiver is gone");
    }
}

fn fail(slice: &Slice, error: AsrError) {
    if matches!(error, AsrError::Cancelled) {
        return;
    }
    send(
        slice,
        Err(WindowFailure {
            index: slice.spec.index,
            error,
        }),
    );
}

/// Feature bytes the front end uploads for `samples` of audio, exact from the shapes.
#[must_use]
pub(crate) fn feature_bytes(samples: u64) -> u64 {
    (samples / MEL_HOP + 1) * MEL_BINS * 4
}

/// The waiter thread's loop: finish each dispatched slice as its tokens arrive.
pub(crate) fn wait_loop(rx: &Mutex<Receiver<Dispatched>>, feed: &Feed) {
    loop {
        let next = lock(rx).recv();
        let Ok(done) = next else { return };
        finish(done);
        feed.pump();
    }
}

fn finish(d: Dispatched) {
    let Dispatched {
        pending,
        slice,
        queued,
        started,
        ..
    } = d;
    let tokens = pending.wait();
    let compute = started.elapsed();
    let outcome = match tokens {
        Ok(tokens) => result(&slice, &tokens, queued, compute),
        Err(SliceError::Oom(m)) => Err(AsrError::Oom(m)),
        Err(SliceError::Failed(m)) => Err(AsrError::Backend(m)),
    };
    match outcome {
        Ok(r) => send(&slice, Ok(r)),
        Err(e) => fail(&slice, e),
    }
}

/// The calibrated, validated result of one slice.
fn result(
    slice: &Slice,
    tokens: &[Token],
    queued: Duration,
    compute: Duration,
) -> Result<WindowResult, AsrError> {
    let audio_len_s = slice.job.pcm.watermark() as f64 / RATE;
    let samples = slice.spec.samples();
    let from_s = slice.spec.bounds().map_or(0.0, |b| b.start as f64 / RATE);
    let mut words = words_from_tokens(tokens);
    for w in &mut words {
        w.start_s += from_s;
        w.end_s += from_s;
    }
    let segments = segments_from_words(words, &slice.job.segments);
    let checked = finish_segments(segments, slice.job.offset_ms, audio_len_s)?;
    Ok(WindowResult {
        index: slice.spec.index,
        segments: checked,
        language: None,
        mean_token_confidence: mean_confidence(tokens),
        stats: WindowStats {
            queue_s: queued.as_secs_f64(),
            compute_s: compute.as_secs_f64(),
            h2d_bytes: feature_bytes(samples),
            d2h_bytes: tokens.len() as u64 * TOKEN_RECORD_BYTES,
        },
        alignatt: None,
    })
}
