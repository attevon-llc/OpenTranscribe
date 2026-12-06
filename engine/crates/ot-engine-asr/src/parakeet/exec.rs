//! The executor on the model runner's thread, and the waiter threads behind it (Wave 2 plan
//! section 10.3).
//!
//! The runner hands over one slice at a time, in the order the class queue chose. For each:
//!
//! 1. wait for an in-flight permit ([`Permits`]), which bounds the host `f32` of the whole
//!    backend at `max_slices_in_flight` slices;
//! 2. take the model from the registry (loading it if it is not resident) and lease the
//!    workspace for the unit;
//! 3. read the slice's range from the spool into its own `Arc<[f32]>` and submit it to
//!    scriptrs' scheduler, which batches its 30 s windows with every other slice's;
//! 4. hand the pending result to a waiter, which blocks in `PendingTranscription::wait`,
//!    builds the words, applies the calibration once and sends the window result.
//!
//! A cancelled job's queued slices are dropped before step 2; one already on the device finishes
//! and its result is discarded (the latency of a cancel is that batch).

use std::sync::mpsc::{Receiver, SyncSender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::{LoadedModel, ModelHandle, ModelId, ModelRegistry, RegistryError, UnitError};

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
pub const MEL_BINS: u64 = 128;

/// Samples per mel frame (`MEL_HOP_SAMPLES`).
const MEL_HOP: u64 = 160;

/// Bytes the host reads back per token: its id and its duration, both 32-bit.
pub const TOKEN_RECORD_BYTES: u64 = 8;

/// How long a load that the registry asks to wait is retried before the slice fails.
const LOAD_RETRY_CAP: Duration = Duration::from_secs(1);

/// The longest an executor waits for a permit without looking at its job's cancel flag again.
const PERMIT_POLL: Duration = Duration::from_secs(1);

/// The scheduler of the model the registry has loaded.
pub struct LoadedParakeet {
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

/// A counting semaphore over `std` primitives: the in-flight bound.
#[derive(Debug)]
pub struct Permits {
    free: Mutex<u32>,
    freed: Condvar,
}

impl Permits {
    /// `n` permits.
    #[must_use]
    pub fn new(n: u32) -> Arc<Self> {
        Arc::new(Self {
            free: Mutex::new(n),
            freed: Condvar::new(),
        })
    }

    /// A permit, waiting until one is free; `None` when `stop()` turns true while waiting.
    pub fn acquire(self: &Arc<Self>, stop: impl Fn() -> bool) -> Option<Permit> {
        let mut free = lock(&self.free);
        loop {
            if stop() {
                return None;
            }
            if *free > 0 {
                *free -= 1;
                return Some(Permit(Arc::clone(self)));
            }
            free = self
                .freed
                .wait_timeout(free, PERMIT_POLL)
                .map_or_else(|e| e.into_inner().0, |(g, _)| g);
        }
    }

    /// Permits free now.
    #[must_use]
    pub fn available(&self) -> u32 {
        *lock(&self.free)
    }
}

/// One in-flight slot; released on drop.
#[derive(Debug)]
pub struct Permit(Arc<Permits>);

impl Drop for Permit {
    fn drop(&mut self) {
        *lock(&self.0.free) += 1;
        self.0.freed.notify_one();
    }
}

/// A slice on the device, waiting for its tokens.
pub struct Dispatched {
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

/// Everything the runner thread's closure needs.
pub struct Executor {
    /// The registry the model is loaded through.
    pub registry: ModelRegistry,
    /// The model's id.
    pub model: ModelId,
    /// The feed that refills the runner's queue.
    pub feed: Arc<Feed>,
    /// The in-flight bound.
    pub permits: Arc<Permits>,
    /// To the waiter threads; bounded by the number of permits.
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
    pub fn run(&self, batch: Batch<Slice, ()>) {
        for item in batch.items {
            self.dispatch(item.item, item.queued);
        }
        self.feed.pump();
    }

    fn dispatch(&self, slice: Slice, queued: Duration) {
        let job = Arc::clone(&slice.job);
        let Some(permit) = self.permits.acquire(|| job.cancel.is_cancelled()) else {
            return;
        };
        let started = Instant::now();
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
        let pending = self
            .registry
            .run_unit(&handle, 1, |model, _workspace| {
                let loaded = model
                    .as_any()
                    .downcast_ref::<LoadedParakeet>()
                    .ok_or_else(|| UnitError::Failed("the model is not a Parakeet".to_owned()))?;
                loaded
                    .scheduler
                    .submit(Arc::clone(&audio))
                    .map_err(|e| match e {
                        SliceError::Oom(_) => UnitError::OutOfMemory,
                        SliceError::Failed(m) => UnitError::Failed(m),
                    })
            })
            .map_err(|e| match e {
                ot_engine_gpu::RunError::Failed(m) => AsrError::Backend(m),
                ot_engine_gpu::RunError::Registry(r) => registry_error(r),
            })?;
        Ok((pending, handle))
    }

    /// The model, loading it if it is absent; a load that has to wait is asked again after the
    /// registry's hint until the registry gives up (`admission.load_wait_s`).
    fn acquire(&self, waiting_since: Instant) -> Result<ModelHandle, AsrError> {
        loop {
            match self.registry.acquire(&self.model, waiting_since) {
                Ok(handle) => return Ok(handle),
                Err(RegistryError::Wait { retry_after, .. }) => {
                    std::thread::sleep(retry_after.min(LOAD_RETRY_CAP));
                }
                Err(other) => return Err(registry_error(other)),
            }
        }
    }
}

fn registry_error(e: RegistryError) -> AsrError {
    match e {
        RegistryError::ResourceExhausted { retry_after, .. }
        | RegistryError::Wait { retry_after, .. } => AsrError::Busy {
            retry_after_ms: u64::try_from(retry_after.as_millis()).unwrap_or(u64::MAX),
        },
        RegistryError::UnitOutOfMemory { .. } | RegistryError::Shrink { .. } => {
            AsrError::Oom(e.to_string())
        }
        RegistryError::Load { error, .. } => AsrError::ModelMissing(error.to_string()),
        other => AsrError::Backend(other.to_string()),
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
pub fn feature_bytes(samples: u64) -> u64 {
    (samples / MEL_HOP + 1) * MEL_BINS * 4
}

/// The waiter thread's loop: finish each dispatched slice as its tokens arrive.
pub fn wait_loop(rx: &Mutex<Receiver<Dispatched>>, feed: &Feed) {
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
    })
}
