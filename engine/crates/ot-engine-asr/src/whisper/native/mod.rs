//! The native Whisper backend: `ot-whisper`'s decode lane behind
//! [`AsrBackend`] and [`LanguageIdentifier`], decoding as v0.7.0 does (faster-whisper 1.2.1's
//! batched pipeline on CTranslate2: beam 5, the batched VAD windows, language detection, word
//! timestamps from the cross-attention alignment, v0.7.0's segment clean-up).
//!
//! **One model, every job.** The model lives on its device thread (`resident`), which owns every
//! CUDA object and builds the model when it is placed: by the card's model registry on CUDA
//! (pinned at start, or lazy on its first window and evictable once idle), or once at start
//! ([`NativeResidence`]). One model runner thread
//! ([`ot_engine_gpu::runner::ModelRunner::spawn_continuous`]) drives it through a `proxy`.
//! Every job's windows go through that runner's dynamic batcher (class priority, fairness,
//! bounded) into one decode lane, and a window takes the rows another window frees while the rest
//! keep decoding, so concurrent files share the weights and the lane (continuous batching).
//! `submit` never blocks; results arrive on the job's sink in window order. A job with more
//! windows than the batcher's queue holds waits in the `feed` and enters as room frees.
//!
//! Modules:
//!
//! - [`text`]: tokenizer, prompt, suppression.
//! - [`alignatt`]: a live update under the AlignAtt policy (its input and its words).
//! - [`segments`]: a decoded window to its segments on the file's timeline.
//! - [`exec`]: the executor over the lanes.
//! - `deliver`: finished windows turned into results off the device thread.
//! - `open`: the jobs held in the executor's reorder buffer, let go of when they end early.
//! - [`layout`]: a job's windows on the speech timeline, whole or growing until its seal.
//! - `streamed`: a job opened while the VAD scan still plans it.
//! - [`device`]: the CUDA or host lanes it drives, built on the device thread.
//! - `resident`: the device thread and the link to it.
//! - `proxy`: the runner thread's side of that link.
//!
//! Temperature fallback is not run, as v0.7.0 never ran it. `hallucination_silence_threshold` is
//! served (v0.7.0's batched pipeline overwrote it with `None`, so the setting never did anything
//! there): see [`filters`].

pub mod alignatt;
mod deliver;
pub mod device;
pub mod devpcm;
pub mod engine;
pub mod exec;
mod feed;
pub mod filters;
mod launch;
pub mod layout;
mod loader;
mod open;
#[cfg(feature = "test-fakes")]
mod probe;
mod proxy;
mod resident;
pub mod segments;
mod streamed;
pub mod text;

use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_core::{AudioSeconds, Class, JobCtx};
use ot_engine_gpu::batcher::{BatcherConfig, Submission as BatcherSubmission};
use ot_engine_gpu::runner::{ModelRunner, RunnerHandle, SubmitError};
use ot_engine_gpu::{ModelId, ModelRegistry, Residency, WorkGuard};
use ot_whisper::lane::LaneRules;
use ot_whisper::lid::{language_rules, language_search};
use ot_whisper::mel::{HOP, PadMode};
use ot_whisper::reference::search::{Arithmetic, WindowSearch};
use ot_whisper::search::DecodeOptions;
use ot_whisper::weights::ModelWeights;

pub use device::{Budget, LaneSizes, NativeDevice, SlotLease, slot_lease};
pub use engine::{Covered, CoveredLeases, EngineObserver};
pub use exec::OnFault;
pub(crate) use exec::{JobPlan, Kind, WindowAudio, Work, read_spans};
pub(crate) use text::Prompt;
pub use text::WhisperText;

#[cfg(feature = "test-fakes")]
pub use probe::DeviceProbe;

use device::WhisperDevice;
use feed::Feed;
pub use launch::WHISPER_GROUP;
use launch::{Launched, launch};
use layout::Layout;
use resident::{Device, DeviceLink, DeviceThread};

use crate::PcmRead;
use crate::backend::{
    AsrBackend, LanguageIdentifier, ModelHold, OpenJob, PcmSource, Submission, WindowPlanner,
    WindowSink,
};
use crate::descriptors::ModelDescriptor;
use crate::error::AsrError;
use crate::options::AsrOptions;
use crate::types::{AsrCapabilities, Family, LanguageScore, Task, WindowSpec};
use crate::whisper::plan::{SpeechRules, WhisperPlanner};

/// The file the exported model directory carries the tokenizer in.
pub const TOKENIZER_FILE: &str = ot_whisper::export::TOKENIZER_FILE;

/// How long a language detection may take once queued.
const DETECT_TIMEOUT: Duration = Duration::from_secs(300);

/// How long dropping the backend waits for the runner to run what is queued and for the device
/// thread to free its frame (the compose stop grace period, 30 s); past it the threads are left
/// to end on their own.
const DROP_DRAIN: Duration = Duration::from_secs(30);

/// Mel frames of one detection window (30 s).
const DETECT_FRAMES: usize = 3000;

/// How the backend is built.
#[derive(Debug, Clone)]
pub struct NativeConfig {
    /// The exported model: `manifest.json`, `weights.safetensors` and [`TOKENIZER_FILE`].
    pub dir: PathBuf,
    /// Where it runs.
    pub device: NativeDevice,
    /// The decode lane.
    pub sizes: LaneSizes,
    /// The runner's dynamic batcher (`[models.<id>.batching]`).
    pub batcher: BatcherConfig,
    /// Metrics, tuning and the DevicePcm arena.
    pub budget: Budget,
    /// Who decides when the model is on the card.
    pub residence: NativeResidence,
}

/// Who decides when the model is on the card.
#[derive(Debug, Clone)]
pub enum NativeResidence {
    /// Register with the card's registry, which leases the whole resident footprint and evicts
    /// for it: a pinned model loads now and stays; a lazy one loads on its first batch and may be
    /// evicted once nothing of it is queued or in flight.
    Registry {
        /// The card's registry.
        registry: ModelRegistry,
        /// Pinned or lazy (`models.<id>.residency`).
        residency: Residency,
        /// The class it serves, which orders its eviction against the other lazy models.
        class: Class,
    },
    /// Load now and keep until shutdown, outside any registry (the host lane, or an engine
    /// without a card).
    Fixed,
}

/// The native Whisper backend of one model (module docs).
pub struct NativeWhisper {
    descriptor: ModelDescriptor,
    capabilities: AsrCapabilities,
    text: Arc<WhisperText>,
    rules: LaneRules,
    arithmetic: Arithmetic,
    width: usize,
    handle: RunnerHandle<Work, Kind>,
    runner: Mutex<Option<ModelRunner<Work, Kind>>>,
    link: Arc<DeviceLink>,
    device: Mutex<Option<DeviceThread>>,
    feed: Arc<Feed>,
    registry: Option<(ModelRegistry, ModelId)>,
    next_job: AtomicU64,
}

impl std::fmt::Debug for NativeWhisper {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("NativeWhisper")
            .field("model", &self.descriptor.engine_id)
            .finish_non_exhaustive()
    }
}

/// Dropping the backend is [`NativeWhisper::shutdown`]: the runner and the device thread are
/// joined on the dropping thread, so the frame (device weights, lanes, graphs, the CUDA runtime)
/// is freed before the drop returns. Left to the device thread noticing that every link is gone,
/// the frame was freed asynchronously, and a process that dropped the backend at the end of
/// `main` raced the CUDA libraries' own exit handlers (SIGSEGV at exit after a clean drain).
impl Drop for NativeWhisper {
    fn drop(&mut self) {
        // An error is a thread that did not stop in time: it ends on its own.
        let _ = self.shutdown(DROP_DRAIN);
    }
}

fn missing(what: impl std::fmt::Display) -> AsrError {
    AsrError::ModelMissing(what.to_string())
}

impl NativeWhisper {
    /// Verifies the model of `descriptor` in `config.dir`, starts its device thread, places it
    /// (`config.residence`: a fixed or pinned model is loaded before this returns, a lazy one on
    /// its first batch) and starts its runner. `on_fault` is called when the device later fails or
    /// stops answering (the engine trips its fault latch there).
    ///
    /// # Errors
    ///
    /// [`AsrError::ModelMissing`] when the files do not load or verify, the descriptor is not a
    /// Whisper model, or the device cannot run it; [`AsrError::Busy`] when a pinned model found
    /// no room within `admission.load_wait_s`; [`AsrError::Backend`] when a thread cannot start
    /// or the model is already registered.
    pub fn start(
        descriptor: ModelDescriptor,
        config: &NativeConfig,
        on_fault: OnFault,
    ) -> Result<Self, AsrError> {
        Self::start_with(descriptor, config, on_fault, |device| device)
    }

    /// [`Self::start`] with the device thread's builds behind `probe`'s test seams.
    ///
    /// # Errors
    ///
    /// As [`Self::start`].
    #[cfg(feature = "test-fakes")]
    pub fn start_probed(
        descriptor: ModelDescriptor,
        config: &NativeConfig,
        on_fault: OnFault,
        probe: DeviceProbe,
    ) -> Result<Self, AsrError> {
        Self::start_with(descriptor, config, on_fault, |device| {
            probe::Probed::new(device, probe)
        })
    }

    fn start_with<D: Device>(
        descriptor: ModelDescriptor,
        config: &NativeConfig,
        on_fault: OnFault,
        wrap: impl FnOnce(WhisperDevice) -> D,
    ) -> Result<Self, AsrError> {
        if descriptor.family != Family::Whisper {
            return Err(missing(format!(
                "{} is not a Whisper model",
                descriptor.engine_id
            )));
        }
        let weights = ModelWeights::open(&config.dir)
            .map_err(|e| missing(format!("{}: {e}", config.dir.display())))?;
        let manifest = weights.manifest().clone();
        let text = Arc::new(WhisperText::new(
            &config.dir.join(TOKENIZER_FILE),
            manifest,
        )?);
        let arithmetic = match config.device {
            NativeDevice::Cuda { .. } => Arithmetic::F16,
            NativeDevice::Cpu { .. } | NativeDevice::Host => Arithmetic::F32,
        };
        let m = text.manifest();
        let special = m.special_tokens().map_err(missing)?;
        let template = DecodeOptions::faster_whisper_batched(text.suppress_tokens())
            .window_search(special, &m.begin_suppress_tokens, arithmetic)
            .map_err(missing)?;
        let rules = LaneRules::of(&template.rules);
        let lid_rules = language_rules(m, arithmetic).map_err(missing)?;
        let lid_search = language_search(&lid_rules);
        let capabilities = AsrCapabilities {
            family: Family::Whisper,
            languages: descriptor.languages.clone(),
            translate: descriptor.supports(Task::Translate),
            vocabulary_boost: true,
            timestamp_grid_ms: descriptor.timestamp_grid_ms,
            max_window_s: 30.0,
            cpu: !matches!(config.device, NativeDevice::Cuda { .. }),
            cuda: matches!(config.device, NativeDevice::Cuda { .. }),
        };
        let feed = Arc::new(Feed::default());
        let setup = device::Setup {
            weights,
            text: Arc::clone(&text),
            rules: rules.clone(),
            lid_rules,
            lid_search,
            sizes: config.sizes,
            device: config.device.clone(),
            on_fault: Arc::clone(&on_fault),
            feed: Arc::clone(&feed),
            budget: config.budget.clone(),
        };
        let Launched {
            link,
            device,
            runner,
            registry,
        } = launch(
            ModelId::new(&descriptor.engine_id),
            config,
            setup,
            wrap,
            on_fault,
        )?;
        Ok(Self {
            descriptor,
            capabilities,
            text,
            rules,
            arithmetic,
            width: config.sizes.width,
            handle: runner.handle(),
            runner: Mutex::new(Some(runner)),
            link,
            device: Mutex::new(Some(device)),
            feed,
            registry,
            next_job: AtomicU64::new(0),
        })
    }

    /// Stops the runner: finishes what is queued and in flight, then stops the device thread,
    /// waiting at most `timeout` for each.
    ///
    /// # Errors
    ///
    /// The runner's or the device thread's error when it does not stop in time; it is left to
    /// finish on its own, never killed.
    pub fn shutdown(&self, timeout: Duration) -> Result<(), AsrError> {
        let runner = self
            .runner
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(r) = runner {
            r.shutdown(timeout)
                .map_err(|e| AsrError::Backend(e.to_string()))?;
        }
        let device = self
            .device
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        match device {
            Some(d) => {
                self.link.stop();
                d.join(timeout)
                    .map_err(|e| AsrError::Backend(format!("the Whisper device thread: {e}")))
            }
            None => Ok(()),
        }
    }

    /// The model's tokenizer and token facts.
    #[must_use]
    pub fn text(&self) -> &WhisperText {
        &self.text
    }

    /// The search of a request: the batched pipeline's defaults with its beam and repetition
    /// penalty.
    fn search(&self, opts: &AsrOptions) -> Result<WindowSearch, AsrError> {
        let width = usize::try_from(opts.beam).unwrap_or(usize::MAX);
        if width > self.width {
            return Err(AsrError::Unsupported(format!(
                "beam {width}: the native lane is {} rows wide",
                self.width
            )));
        }
        let m = self.text.manifest();
        let special = m
            .special_tokens()
            .map_err(|e| AsrError::Backend(e.to_string()))?;
        let search = DecodeOptions {
            beam_size: opts.beam,
            repetition_penalty: f64::from(opts.repetition_penalty),
            ..DecodeOptions::faster_whisper_batched(self.text.suppress_tokens())
        }
        .window_search(special, &m.begin_suppress_tokens, self.arithmetic)
        .map_err(|e| AsrError::Unsupported(e.to_string()))?;
        if LaneRules::of(&search.rules) != self.rules {
            return Err(AsrError::Unsupported(
                "the request's suppression rules differ from the lane's".into(),
            ));
        }
        Ok(search)
    }

    /// The language a submission decodes in.
    fn language(&self, opts: &AsrOptions) -> Result<String, AsrError> {
        match (&opts.language, self.text.multilingual()) {
            (Some(code), _) => {
                if self.text.multilingual() && self.text.language_token(code).is_none() {
                    return Err(AsrError::Unsupported(format!("language {code:?}")));
                }
                Ok(code.clone())
            }
            (None, false) => Ok("en".to_owned()),
            (None, true) => Err(AsrError::Unsupported(
                "no language: detect it first (LanguageIdentifier::detect)".into(),
            )),
        }
    }

    /// One item of work of the model in the card's registry, so it is not evicted while the item
    /// is queued or in flight; `None` outside the registry. A short lock: never blocks the caller.
    fn work(&self) -> Result<Option<WorkGuard>, AsrError> {
        self.registry
            .as_ref()
            .map(|(registry, id)| registry.work(id))
            .transpose()
            .map_err(AsrError::from)
    }

    fn queue(&self, ctx: &JobCtx, cost: f64, kind: Kind, work: Work) -> Result<(), AsrError> {
        let submission = BatcherSubmission {
            class: ctx.class,
            fairness: ctx.fairness,
            cost: AudioSeconds(cost),
            key: kind,
            item: work,
        };
        match self.handle.submit(submission) {
            Ok(()) => Ok(()),
            Err(SubmitError::Busy(busy)) => Err(AsrError::Busy {
                retry_after_ms: u64::try_from(busy.retry_after.as_millis()).unwrap_or(u64::MAX),
            }),
            Err(SubmitError::Closed(_)) => Err(AsrError::Backend(
                "the native Whisper runner is stopped".into(),
            )),
        }
    }
}

/// The host reader of `pcm`. The match names every arm, so the device arm fails to compile here
/// the day it is added, and is then answered on purpose.
fn host(pcm: PcmSource<'_>) -> &dyn PcmRead {
    match pcm {
        PcmSource::Host(read) => read,
    }
}

impl AsrBackend for NativeWhisper {
    fn descriptor(&self) -> &ModelDescriptor {
        &self.descriptor
    }

    fn capabilities(&self) -> &AsrCapabilities {
        &self.capabilities
    }

    fn admit(&self) -> Result<(), AsrError> {
        match &self.registry {
            Some((registry, id)) => registry.admit(id).map_err(AsrError::from),
            None => Ok(()),
        }
    }

    /// One unit of work counted against the model while the hold lives (a live session's
    /// hold between its windows); `None` for a model loaded once outside the registry.
    fn hold(&self) -> Result<Option<ModelHold>, AsrError> {
        Ok(self.work()?.map(|work| Box::new(work) as ModelHold))
    }

    fn keep(&self) {
        if let Some((registry, id)) = &self.registry {
            registry.keep(id);
        }
    }

    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner> {
        Box::new(WhisperPlanner::new(SpeechRules::whisper(&opts.vad)))
    }

    /// Reads every window now and queues the job (see `queue_job`).
    fn submit(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.queue_job(ctx, JobAudio::Now(host(pcm)), opts, work)
    }

    /// Keeps the spool: each window is read when the lane admits it, so the queued windows of a
    /// long file hold only their spans.
    fn submit_shared(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn PcmRead>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.queue_job(ctx, JobAudio::Shared(pcm), opts, work)
    }

    /// A batch job's windows as the scan plans them (`streamed`). A live update is one window
    /// and is submitted; a job with the hallucination rule is too, because the rule reads the
    /// file's length before the next window can be timed.
    fn open(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn PcmRead>,
        opts: &AsrOptions,
        sink: WindowSink,
    ) -> Result<Option<Box<dyn OpenJob>>, AsrError> {
        streamed::open(self, ctx, pcm, opts, sink)
    }
}

/// Where a job's windows are read from.
enum JobAudio<'a> {
    /// A borrowed reader: every window is read at submission.
    Now(&'a dyn PcmRead),
    /// The job's spool: each window is read when the lane admits it.
    Shared(Arc<dyn PcmRead>),
}

impl NativeWhisper {
    /// The decoder input of a submission of `windows` windows: the batched pipeline's prompt,
    /// or a live AlignAtt update's (one window), with what its result needs.
    fn decoder_input(
        &self,
        language: &str,
        opts: &AsrOptions,
        windows: usize,
    ) -> Result<(Prompt, Option<alignatt::AlignAttJob>), AsrError> {
        let Some(request) = &opts.alignatt else {
            let prompt = self.text.prompt(
                language,
                opts.task,
                opts.hotwords.as_deref(),
                opts.initial_prompt.as_deref(),
            )?;
            return Ok((prompt, None));
        };
        if windows != 1 {
            return Err(AsrError::Unsupported(
                "an AlignAtt update is one window".into(),
            ));
        }
        let (prompt, context) = alignatt::prompt(&self.text, language, opts.task, request)?;
        let job = alignatt::AlignAttJob {
            request: request.clone(),
            context,
        };
        Ok((prompt, Some(job)))
    }

    /// Queues a whole job: every window of the recording, indexed from 0 in order, in one
    /// submission (the word timing of a window depends on the windows before it, and its times
    /// map back through every speech chunk of the file).
    fn queue_job(
        &self,
        ctx: &JobCtx,
        audio: JobAudio<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        let (read, shared): (&dyn PcmRead, Option<Arc<dyn PcmRead>>) = match &audio {
            JobAudio::Now(read) => (*read, None),
            JobAudio::Shared(pcm) => (&**pcm, Some(Arc::clone(pcm))),
        };
        self.check(ctx, opts)?;
        let Submission { windows, sink } = work;
        if windows.is_empty() {
            return Ok(());
        }
        if windows
            .iter()
            .enumerate()
            .any(|(i, w)| w.index as usize != i)
        {
            return Err(AsrError::Unsupported(
                "the native backend takes a job's windows in one submission, indexed from 0".into(),
            ));
        }
        let layout = Layout::whole(&windows, audio_len_s(read));
        let job = self.plan_job(ctx, opts, (sink, shared.clone()), layout)?;
        let mut work = Vec::with_capacity(windows.len());
        for w in &windows {
            let audio = if shared.is_some() {
                WindowAudio::Spans(w.spans.clone())
            } else {
                WindowAudio::Read(read_spans(read, &w.spans)?)
            };
            work.push(Work::Window {
                job: Arc::clone(&job),
                index: w.index,
                audio,
            });
        }
        if self
            .runner
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_none()
        {
            return Err(AsrError::Backend(
                "the native Whisper runner is stopped".into(),
            ));
        }
        self.feed.submit(&job, work);
        Ok(())
    }

    /// What every submission is checked for before its windows are looked at.
    fn check(&self, ctx: &JobCtx, opts: &AsrOptions) -> Result<(), AsrError> {
        opts.validate()?;
        if ctx.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        if opts.task == Task::Translate && !self.capabilities.translate {
            return Err(AsrError::Unsupported(format!(
                "translate: {} only transcribes",
                self.descriptor.engine_id
            )));
        }
        Ok(())
    }

    /// The plan a job's windows share: its language, prompt and search, where its results go
    /// and the audio they are read from, laid out as `layout` says (the windows known so far).
    fn plan_job(
        &self,
        ctx: &JobCtx,
        opts: &AsrOptions,
        (sink, source): (WindowSink, Option<Arc<dyn PcmRead>>),
        layout: Layout,
    ) -> Result<Arc<JobPlan>, AsrError> {
        let language = self.language(opts)?;
        let (prompt, alignatt) = self.decoder_input(&language, opts, layout.len())?;
        let mut search = self.search(opts)?;
        if alignatt.is_some() {
            search.max_new_tokens = alignatt::max_new_tokens(prompt.tokens.len());
        }
        Ok(Arc::new(JobPlan {
            id: self.next_job.fetch_add(1, Ordering::Relaxed),
            layout: Mutex::new(layout),
            prompt,
            search,
            alignatt,
            language: LanguageScore {
                code: language,
                probability: 1.0,
            },
            offset_ms: self.descriptor.timing_offset_ms,
            hallucination_silence_s: opts.hallucination_silence_threshold.map(f64::from),
            normaliser: self.descriptor.word_normaliser,
            sink,
            cancel: ctx.cancel.child_token(),
            class: ctx.class,
            fairness: ctx.fairness,
            backlog: Mutex::new(VecDeque::new()),
            source,
            _work: self.work()?,
        }))
    }
}

/// Seconds of audio readable from `read` (the file's length once it is complete).
#[expect(
    clippy::cast_precision_loss,
    reason = "a sample count is far below 2^52"
)]
fn audio_len_s(read: &dyn PcmRead) -> f64 {
    read.watermark() as f64 / 16_000.0
}

impl NativeWhisper {
    /// Like [`LanguageIdentifier::detect`], with the probability faster-whisper reports for the
    /// language a submission is then given. With no probe (a file without speech) the model
    /// classifies faster-whisper's one dummy frame, as v0.7.0 does.
    ///
    /// # Errors
    ///
    /// As [`LanguageIdentifier::detect`].
    pub(crate) fn detect_language(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        probes: &[WindowSpec],
    ) -> Result<LanguageScore, AsrError> {
        if !self.text.multilingual() {
            return Ok(LanguageScore {
                code: "en".into(),
                probability: 1.0,
            });
        }
        if ctx.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        let read = host(pcm);
        let mut audio = Vec::new();
        let mut frames = 0;
        for w in probes {
            if frames >= DETECT_FRAMES {
                break;
            }
            let p = read_spans(read, &w.spans)?;
            frames += detect_frames(p.len());
            audio.push(p);
        }
        let (reply, answer) = mpsc::sync_channel(1);
        let detect = Work::Detect {
            pcm: audio,
            reply,
            cancel: ctx.cancel.clone(),
            _work: self.work()?,
        };
        self.queue(ctx, 30.0, Kind::Detect, detect)?;
        let wait = ctx
            .deadline
            .saturating_duration_since(tokio::time::Instant::now())
            .min(DETECT_TIMEOUT);
        answer.recv_timeout(wait).map_err(|_| {
            AsrError::Backend("the language detection did not answer in time".into())
        })?
    }
}

impl LanguageIdentifier for NativeWhisper {
    /// faster-whisper's detection with `language_detection_segments = 1`: the probes together
    /// are one segment, their features laid end to end and the first 30 s classified (a file's
    /// windows, in order, are the probes). One list comes back, holding the language chosen.
    fn detect(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
        Ok(vec![vec![self.detect_language(ctx, pcm, probes)?]])
    }

    /// The probes up to the one that fills the detection's 30 s, as `detect_language` reads
    /// them (a probe's samples are its spans'); none for an English-only model, which reads
    /// nothing. `None` while the probes do not fill it.
    fn probes_read(&self, probes: &[WindowSpec]) -> Option<usize> {
        if !self.text.multilingual() {
            return Some(0);
        }
        let mut frames = 0;
        for (i, w) in probes.iter().enumerate() {
            if frames >= DETECT_FRAMES {
                return Some(i);
            }
            frames += detect_frames(usize::try_from(w.samples()).unwrap_or(usize::MAX));
        }
        (frames >= DETECT_FRAMES).then_some(probes.len())
    }
}

/// Mel frames a probe of `samples` samples adds to the detection window.
fn detect_frames(samples: usize) -> usize {
    PadMode::FeaturesZero
        .frames(samples)
        .map_or(samples / HOP, |f| f.out_frames)
}
