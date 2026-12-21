//! Fakes for the tests of this crate and of the crates above it (feature `test-fakes`):
//! [`FakePcm`], [`FakeBackend`] with its [`FixedPlanner`], and [`job_ctx`].
//!
//! The fake backend has the real backend's contract: `submit` takes all of a batch or none and
//! answers [`AsrError::Busy`] instead of blocking, results go through
//! [`finish_segments`](crate::calibration::finish_segments) and arrive on the sink from a
//! worker thread, and a cancelled job's windows fail with [`AsrError::Cancelled`].

use std::ops::Range;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, SyncSender, TrySendError};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use ot_engine_audio::spool::{PcmError, PcmRead, check_range};
use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, FairnessKey, JobCtx, JobId, JobSpec, Permit,
    Readiness,
};
use ot_engine_vad::{FRAME_SAMPLES, SAMPLE_RATE, VadFrames};
use tokio_util::sync::CancellationToken;

use crate::backend::{
    AsrBackend, OpenJob, PcmSource, Submission, WindowFailure, WindowPlanner, WindowSink,
};
use crate::calibration::finish_segments;
use crate::descriptors::{LanguageSet, Licence, ModelDescriptor, Runtime, Tier, WordNormaliser};
use crate::error::AsrError;
use crate::options::{AlignAttRequest, AsrOptions};
use crate::types::{
    AlignAttOutcome, AsrCapabilities, Family, Segment, Task, WindowResult, WindowSpec, Word,
};

mod open;

/// Seconds of a sample index at 16 kHz.
#[expect(
    clippy::cast_precision_loss,
    reason = "sample counts stay far below 2^52"
)]
fn seconds(sample: u64) -> f64 {
    sample as f64 / f64::from(SAMPLE_RATE)
}

/// In-memory PCM whose watermark the test moves, standing in for a spool being written.
#[derive(Debug, Default)]
pub struct FakePcm {
    samples: Vec<f32>,
    watermark: AtomicUsize,
    complete: std::sync::atomic::AtomicBool,
}

impl FakePcm {
    /// The whole recording readable and complete.
    #[must_use]
    pub fn complete(samples: Vec<f32>) -> Self {
        let n = samples.len();
        Self {
            samples,
            watermark: AtomicUsize::new(n),
            complete: true.into(),
        }
    }

    /// The recording with nothing readable yet; [`advance`](Self::advance) makes it grow.
    #[must_use]
    pub fn growing(samples: Vec<f32>) -> Self {
        Self {
            samples,
            watermark: AtomicUsize::new(0),
            complete: false.into(),
        }
    }

    /// Makes `n` more samples readable; marks the recording complete when it reaches the end.
    pub fn advance(&self, n: usize) {
        let total = self.samples.len();
        let now = self
            .watermark
            .load(Ordering::Acquire)
            .saturating_add(n)
            .min(total);
        self.watermark.store(now, Ordering::Release);
        if now == total {
            self.complete.store(true, Ordering::Release);
        }
    }

    fn slice(&self, range: &Range<u64>, len: usize) -> Result<&[f32], PcmError> {
        check_range(range, len, self.watermark())?;
        let start = usize::try_from(range.start).unwrap_or(usize::MAX);
        self.samples
            .get(start..start.saturating_add(len))
            .ok_or(PcmError::NotReady {
                start: range.start,
                end: range.end,
                watermark: self.watermark(),
            })
    }
}

/// The whole recording, readable yet or not: what a test hands a consumer that takes the
/// recording as `&[f32]` (the diarization runner).
impl std::ops::Deref for FakePcm {
    type Target = [f32];

    fn deref(&self) -> &[f32] {
        &self.samples
    }
}

impl PcmRead for FakePcm {
    fn watermark(&self) -> u64 {
        self.watermark.load(Ordering::Acquire) as u64
    }

    fn is_complete(&self) -> bool {
        self.complete.load(Ordering::Acquire)
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        out.copy_from_slice(self.slice(&range, out.len())?);
        Ok(())
    }

    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        let src = self.slice(&range, out.len())?;
        for (dst, &x) in out.iter_mut().zip(src) {
            #[expect(
                clippy::cast_possible_truncation,
                reason = "clamped to the s16 range first"
            )]
            {
                *dst = (x * 32768.0).clamp(-32768.0, 32767.0) as i16;
            }
        }
        Ok(())
    }
}

/// A job context for tests: admitted by a fresh, ready [`Admission`] with a large budget.
/// Keep the returned [`Permit`] alive as long as the context.
///
/// # Errors
///
/// The admission rejection (only if the limits below are changed).
pub fn job_ctx(cancel: CancellationToken) -> Result<(JobCtx, Permit), ot_engine_core::Rejection> {
    job_ctx_for(0, Class::Bulk, FairnessKey::default(), cancel)
}

/// As [`job_ctx`], for the job numbered `id` of `class` and `fairness`: the contexts of a test
/// with several jobs must differ in id, and in fairness key when the key is what is tested.
///
/// # Errors
///
/// As [`job_ctx`].
pub fn job_ctx_for(
    id: u128,
    class: Class,
    fairness: FairnessKey,
    cancel: CancellationToken,
) -> Result<(JobCtx, Permit), ot_engine_core::Rejection> {
    job_ctx_until(id, class, fairness, cancel, Duration::from_secs(3600))
}

/// As [`job_ctx_for`], with a job whose deadline is `deadline` from now.
///
/// # Errors
///
/// As [`job_ctx`].
pub fn job_ctx_until(
    id: u128,
    class: Class,
    fairness: FairnessKey,
    cancel: CancellationToken,
    deadline: Duration,
) -> Result<(JobCtx, Permit), ot_engine_core::Rejection> {
    let readiness = Readiness::new();
    readiness.set_ready();
    let admission = Admission::new(
        AdmissionLimits {
            max_audio_seconds_in_flight: 1e12,
            unknown_duration_s: 1.0,
        },
        readiness,
        Arc::new(NoDeviceArena),
        Arc::new(EngineMetrics::default()),
    );
    let spec = JobSpec {
        id: JobId(uuid::Uuid::from_u128(id)),
        file_ref: uuid::Uuid::nil(),
        class,
        fairness,
        declared_duration: Some(AudioSeconds(1.0)),
        deadline,
        device_bytes: 0,
    };
    let permit = admission.try_admit(&spec)?;
    let deadline = tokio::time::Instant::now() + deadline;
    let (ctx, _progress) = JobCtx::new(&spec, &permit, cancel, deadline);
    Ok((ctx, permit))
}

/// The descriptor of the fake model: engine id `fake`, Whisper-like, CPU.
#[must_use]
pub fn fake_descriptor() -> ModelDescriptor {
    ModelDescriptor {
        engine_id: "fake".to_owned(),
        catalog_id: "fake".to_owned(),
        repo_id: "opentranscribe/fake".to_owned(),
        family: Family::Whisper,
        runtimes: vec![Runtime::Native],
        tier: Tier::Light,
        languages: LanguageSet::Codes(vec!["en".to_owned()]),
        tasks: vec![Task::Transcribe],
        english_only: true,
        timestamp_grid_ms: 20,
        timing_offset_ms: 0,
        word_normaliser: WordNormaliser::None,
        licence: Licence {
            id: "AGPL-3.0-or-later".to_owned(),
            commercial_use: true,
            acceptance_required: false,
            url: "https://github.com/attevon-llc/OpenTranscribe".to_owned(),
        },
    }
}

/// The words a [`FakeBackend`] answers for a window (raw, before calibration).
pub type Script = dyn Fn(&WindowSpec) -> Vec<Segment> + Send + Sync;

/// The default script: per span, one word per whole second of it, `w<index>.<k>`, starting on
/// the second and lasting half of it; one segment per window.
#[must_use]
pub fn word_per_second(window: &WindowSpec) -> Vec<Segment> {
    let mut words = Vec::new();
    for span in &window.spans {
        let (start, end) = (seconds(span.start), seconds(span.end));
        let mut t = start;
        while t + 1.0 <= end {
            words.push(Word {
                text: format!(" w{}.{}", window.index, words.len()),
                start_s: t,
                end_s: t + 0.5,
                probability: 0.9,
            });
            t += 1.0;
        }
    }
    let (Some(first), Some(last)) = (words.first(), words.last()) else {
        return Vec::new();
    };
    vec![Segment {
        text: words.iter().map(|w| w.text.as_str()).collect(),
        start_s: first.start_s,
        end_s: last.end_s,
        avg_logprob: Some(-0.1),
        no_speech_prob: Some(0.01),
        words,
    }]
}

struct Batch {
    windows: Vec<WindowSpec>,
    sink: WindowSink,
    cancel: CancellationToken,
    alignatt: Option<AlignAttRequest>,
}

/// A scripted backend: answers each window from a [`Script`] after a delay per batch, on its
/// own worker thread, with at most `capacity` windows queued or running. It takes a job's
/// windows in one submission or, as the native Whisper backend does, while they are planned
/// ([`AsrBackend::open`]; [`FakeBackend::whole_submissions`] turns that off).
pub struct FakeBackend {
    descriptor: ModelDescriptor,
    capabilities: AsrCapabilities,
    queue: Arc<Queue>,
    worker: Option<JoinHandle<()>>,
    /// Why admission refuses, when it does ([`FakeBackend::refusing_admission`]).
    admission: Option<String>,
    /// Whether [`AsrBackend::open`] opens a job.
    opens: bool,
    /// How many times the deployment named this model its choice ([`AsrBackend::keep`]).
    kept: Arc<AtomicUsize>,
}

impl std::fmt::Debug for FakeBackend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FakeBackend")
            .field("opens", &self.opens)
            .field("admission", &self.admission)
            .finish_non_exhaustive()
    }
}

impl FakeBackend {
    /// A backend answering from `script`, holding at most `capacity` windows, sleeping `delay`
    /// before each batch.
    #[must_use]
    pub fn new(script: Arc<Script>, capacity: usize, delay: Duration) -> Self {
        Self::named(fake_descriptor(), script, capacity, delay)
    }

    /// As [`new`](Self::new), for the model `descriptor` names (a real catalog entry, so a test
    /// can route between families by their language sets).
    #[must_use]
    pub fn named(
        descriptor: ModelDescriptor,
        script: Arc<Script>,
        capacity: usize,
        delay: Duration,
    ) -> Self {
        let capacity = capacity.max(1);
        let (work, rx) = mpsc::sync_channel::<Batch>(capacity);
        let queue = Arc::new(Queue::new(capacity, delay, work));
        let offset_ms = descriptor.timing_offset_ms;
        let worker = {
            let queue = Arc::clone(&queue);
            std::thread::spawn(move || {
                for batch in rx {
                    std::thread::sleep(delay);
                    for w in batch.windows {
                        let outcome = answer(
                            script.as_ref(),
                            &w,
                            offset_ms,
                            &batch.cancel,
                            batch.alignatt.as_ref(),
                        );
                        queue.inflight.fetch_sub(1, Ordering::AcqRel);
                        // A closed sink means the job ended; its results are not wanted.
                        let _ = batch.sink.blocking_send(outcome);
                    }
                }
            })
        };
        Self {
            capabilities: AsrCapabilities {
                family: descriptor.family,
                languages: descriptor.languages.clone(),
                translate: false,
                vocabulary_boost: descriptor.family == Family::Whisper,
                timestamp_grid_ms: descriptor.timestamp_grid_ms,
                max_window_s: 30.0,
                cpu: true,
                cuda: false,
            },
            descriptor,
            queue,
            worker: Some(worker),
            admission: None,
            opens: true,
            kept: Arc::default(),
        }
    }

    /// How many times the deployment named this model its choice ([`AsrBackend::keep`]).
    #[must_use]
    pub fn kept(&self) -> usize {
        self.kept.load(Ordering::SeqCst)
    }

    /// The same backend, refusing admission with `detail` as a model that no budget can hold.
    #[must_use]
    pub fn refusing_admission(mut self, detail: &str) -> Self {
        self.admission = Some(detail.to_owned());
        self
    }

    /// The same backend, taking a job's windows only in one submission: `open` answers `None`.
    #[must_use]
    pub fn whole_submissions(mut self) -> Self {
        self.opens = false;
        self
    }

    /// Window indexes in the order `submit` (or an open job) accepted them.
    #[must_use]
    pub fn submitted(&self) -> Vec<u32> {
        lock(&self.queue.submitted)
            .iter()
            .map(|&(index, _)| index)
            .collect()
    }

    /// Each accepted window's index and the moment it was accepted, in order.
    #[must_use]
    pub fn submitted_at(&self) -> Vec<(u32, Instant)> {
        lock(&self.queue.submitted).clone()
    }

    /// Open jobs dropped before they were sealed.
    #[must_use]
    pub fn abandoned(&self) -> usize {
        self.queue.abandoned.load(Ordering::Acquire)
    }
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// What a [`FakeBackend`] and its open jobs share: the worker's queue, its capacity and the
/// record of what was accepted.
struct Queue {
    capacity: usize,
    delay: Duration,
    inflight: AtomicUsize,
    submitted: Mutex<Vec<(u32, Instant)>>,
    abandoned: AtomicUsize,
    /// Taken when the backend drops, which ends the worker.
    work: Mutex<Option<SyncSender<Batch>>>,
}

impl Queue {
    fn new(capacity: usize, delay: Duration, work: SyncSender<Batch>) -> Self {
        Self {
            capacity,
            delay,
            inflight: AtomicUsize::new(0),
            submitted: Mutex::default(),
            abandoned: AtomicUsize::new(0),
            work: Mutex::new(Some(work)),
        }
    }

    /// Takes `n` slots, or none when they do not all fit.
    fn reserve(&self, n: usize) -> bool {
        self.inflight
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |held| {
                held.checked_add(n).filter(|&total| total <= self.capacity)
            })
            .is_ok()
    }

    /// Queues all of `batch` for the worker, or none of it ([`AsrError::Busy`]).
    fn enqueue(&self, batch: Batch) -> Result<(), AsrError> {
        let retry_after_ms = u64::try_from(self.delay.as_millis())
            .unwrap_or(u64::MAX)
            .max(1);
        let n = batch.windows.len();
        if !self.reserve(n) {
            return Err(AsrError::Busy { retry_after_ms });
        }
        let indexes: Vec<u32> = batch.windows.iter().map(|w| w.index).collect();
        let sent = match &*lock(&self.work) {
            Some(work) => work.try_send(batch),
            None => Err(TrySendError::Disconnected(batch)),
        };
        if sent.is_err() {
            self.inflight.fetch_sub(n, Ordering::AcqRel);
            return Err(AsrError::Busy { retry_after_ms });
        }
        let now = Instant::now();
        lock(&self.submitted).extend(indexes.into_iter().map(|i| (i, now)));
        Ok(())
    }
}

/// What an AlignAtt update keeps of `segments`: the words after those the earlier updates forced
/// (the script's words are the whole utterance's; one token id stands for each word), which are
/// the words the update commits.
fn alignatt_update(
    segments: Vec<Segment>,
    request: &AlignAttRequest,
) -> (Vec<Segment>, AlignAttOutcome) {
    let mut skip = request.forced.len();
    let mut tokens = Vec::new();
    let mut kept = Vec::new();
    for mut segment in segments {
        let held = skip.min(segment.words.len());
        skip -= held;
        segment.words.drain(..held);
        if segment.words.is_empty() {
            continue;
        }
        segment.text = segment.words.iter().map(|w| w.text.as_str()).collect();
        segment.start_s = segment.words[0].start_s;
        tokens.extend((0..segment.words.len()).map(|_| 1));
        kept.push(segment);
    }
    let outcome = AlignAttOutcome {
        tokens,
        last_attend_frame: request.last_attend_frame,
        context: request.context.clone(),
    };
    (kept, outcome)
}

fn answer(
    script: &Script,
    window: &WindowSpec,
    offset_ms: i32,
    cancel: &CancellationToken,
    alignatt: Option<&AlignAttRequest>,
) -> Result<WindowResult, WindowFailure> {
    let fail = |error| WindowFailure {
        index: window.index,
        error,
    };
    if cancel.is_cancelled() {
        return Err(fail(AsrError::Cancelled));
    }
    let end_s = window.bounds().map_or(0.0, |b| seconds(b.end));
    let (scripted, outcome) = match alignatt {
        Some(request) => {
            let (kept, outcome) = alignatt_update(script(window), request);
            (kept, Some(outcome))
        }
        None => (script(window), None),
    };
    let segments =
        finish_segments(scripted, offset_ms, end_s).map_err(|e| fail(AsrError::Words(e)))?;
    Ok(WindowResult {
        index: window.index,
        segments,
        language: None,
        mean_token_confidence: 0.9,
        stats: crate::types::WindowStats::default(),
        alignatt: outcome,
    })
}

impl Drop for FakeBackend {
    fn drop(&mut self) {
        lock(&self.queue.work).take();
        if let Some(worker) = self.worker.take() {
            // The worker ends when the channel closes; its panic is the test's failure.
            let _ = worker.join();
        }
    }
}

impl AsrBackend for FakeBackend {
    fn descriptor(&self) -> &ModelDescriptor {
        &self.descriptor
    }

    fn capabilities(&self) -> &AsrCapabilities {
        &self.capabilities
    }

    fn admit(&self) -> Result<(), AsrError> {
        match &self.admission {
            Some(detail) => Err(AsrError::ExceedsBudget(detail.clone())),
            None => Ok(()),
        }
    }

    fn keep(&self) {
        self.kept.fetch_add(1, Ordering::SeqCst);
    }

    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner> {
        Box::new(FixedPlanner::new(30.0, opts))
    }

    fn submit(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        let Submission { windows, sink } = work;
        opts.validate()?;
        let PcmSource::Host(_) = pcm;
        if ctx.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        self.queue.enqueue(Batch {
            windows,
            sink,
            cancel: ctx.cancel.clone(),
            alignatt: opts.alignatt.clone(),
        })
    }

    fn open(
        &self,
        ctx: &JobCtx,
        _pcm: Arc<dyn PcmRead>,
        opts: &AsrOptions,
        sink: WindowSink,
    ) -> Result<Option<Box<dyn OpenJob>>, AsrError> {
        if !self.opens || opts.alignatt.is_some() {
            return Ok(None);
        }
        opts.validate()?;
        if ctx.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        Ok(Some(Box::new(open::FakeOpenJob::new(
            Arc::clone(&self.queue),
            sink,
            ctx.cancel.child_token(),
        ))))
    }
}

/// Fixed-length windows over the scanned audio, released once the scan has passed their end.
/// With VAD on, a window none of whose frames reaches the threshold is skipped. The tail is
/// planned by the `push` that sees the complete stream; `finish` covers only what no scan
/// reached, without a VAD decision.
#[derive(Debug, Clone)]
pub struct FixedPlanner {
    window_samples: u64,
    threshold: Option<f32>,
    next_start: u64,
    next_index: u32,
}

impl FixedPlanner {
    /// Windows of `window_s` seconds, honouring `opts.vad`.
    #[must_use]
    pub fn new(window_s: f64, opts: &AsrOptions) -> Self {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "a window length in samples, positive and small"
        )]
        let window_samples = (window_s.max(1.0) * f64::from(SAMPLE_RATE)) as u64;
        Self {
            window_samples,
            threshold: opts.vad.enabled.then_some(opts.vad.threshold),
            next_start: 0,
            next_index: 0,
        }
    }

    fn emit(&mut self, vad: Option<&VadFrames>, end: u64, out: &mut Vec<WindowSpec>) {
        let span = self.next_start..end;
        self.next_start = end;
        let first = usize::try_from(span.start / FRAME_SAMPLES).unwrap_or(usize::MAX);
        let last = usize::try_from(span.end.div_ceil(FRAME_SAMPLES)).unwrap_or(usize::MAX);
        let speech = match (self.threshold, vad) {
            (Some(th), Some(vad)) => vad
                .probs()
                .get(first..last.min(vad.len()))
                .is_some_and(|p| p.iter().any(|&x| x >= th)),
            _ => true,
        };
        if speech && !span.is_empty() {
            out.push(WindowSpec {
                index: self.next_index,
                spans: vec![span],
            });
            self.next_index += 1;
        }
    }
}

impl WindowPlanner for FixedPlanner {
    fn push(&mut self, vad: &VadFrames, pcm_len: u64) -> Vec<WindowSpec> {
        let scanned = vad.audio_samples().min(pcm_len);
        let mut out = Vec::new();
        while self.next_start + self.window_samples <= scanned {
            let end = self.next_start + self.window_samples;
            self.emit(Some(vad), end, &mut out);
        }
        if vad.is_complete() && self.next_start < scanned {
            self.emit(Some(vad), scanned, &mut out);
        }
        out
    }

    fn finish(&mut self, pcm_len: u64) -> Vec<WindowSpec> {
        let mut out = Vec::new();
        while self.next_start < pcm_len {
            let end = (self.next_start + self.window_samples).min(pcm_len);
            self.emit(None, end, &mut out);
        }
        out
    }
}
