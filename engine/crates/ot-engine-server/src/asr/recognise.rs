//! One job's speech recognition: VAD and window planning, then the family that transcribes it
//! (`family`), then every window submitted to that model's backend and the results read back in
//! window order. On the installed Whisper model the windows go to the backend while the scan
//! still plans them (`stream`). CPU work and the backend's blocking calls run on the blocking pool; each model
//! runs on its own runner thread, shared by every job, and reads each window from the job's spool
//! when its lane admits it.
//!
//! Whisper is always loaded and identifies languages; Parakeet models are loaded when the
//! configuration and the card allow, and so are the on-demand Whisper models (`on_demand`), which
//! run only for a job that names one. A job that could run on Parakeet is first checked for its
//! language (the first speech, then probes spread over the recording) so that a language
//! Parakeet lacks reaches Whisper instead.

use std::sync::Arc;

use ot_engine_asr::{
    AsrBackend, AsrOptions, LanguageIdentifier, LanguageScore, ModelDescriptor, PcmRead, PcmSource,
    Segment, Submission, Task, WindowSpec, WindowStream, window_channel,
};
use ot_engine_core::{EngineError, JobCtx, StageName};
use ot_engine_proto::v1 as pb;
use ot_engine_vad::VadFrames;
use tokio_util::sync::CancellationToken;

use super::family::{self, Choice, First, Target, Want};
use super::hot_list::HotList;
use super::route::{self, Ask};
use super::vad::{EarlyScan, PlanFeed, PlannedScan, VadPool};
use crate::ingest::{JobPcm, PcmTap};

mod on_demand;
mod stream;

use stream::{InOrder, PlanStream};

pub use on_demand::WhisperModel;

/// `[lid]`: how sure the language identification must be, and how many probes spread over the
/// recording check a route to Parakeet.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct LidSettings {
    /// A language is taken as identified when its probability is at least this.
    pub min_confidence: f32,
    /// Probes spread over the recording that can overturn a route to Parakeet; 0 for none.
    pub verify_probes: u32,
}

impl Default for LidSettings {
    fn default() -> Self {
        Self {
            min_confidence: 0.5,
            verify_probes: 3,
        }
    }
}

/// What named the model that transcribed a job in `Provenance`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Served {
    /// `Provenance.asr_provider`.
    pub provider: String,
    /// `Provenance.asr_model`: the model id and its revision.
    pub model: String,
}

/// A loaded Parakeet model.
pub struct ParakeetModel {
    backend: Arc<dyn AsrBackend>,
    served: Served,
}

impl std::fmt::Debug for ParakeetModel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ParakeetModel")
            .field("served", &self.served)
            .finish_non_exhaustive()
    }
}

impl ParakeetModel {
    /// The model's engine id.
    #[must_use]
    pub(crate) fn engine_id(&self) -> &str {
        &self.backend.descriptor().engine_id
    }

    /// A loaded model and the provenance it is reported under.
    #[cfg(any(test, feature = "parakeet"))]
    #[must_use]
    pub(crate) fn new(backend: Arc<dyn AsrBackend>, served: Served) -> Self {
        Self { backend, served }
    }
}

/// One job's inputs to a model: its context, its audio and the options it decodes with.
struct Run {
    ctx: JobCtx,
    pcm: Arc<dyn JobPcm>,
    opts: AsrOptions,
    decoding: Decoding,
}

/// Tells a job's other GPU stages that its recognition has started to decode: fired when the
/// model answers the job's first window (so every model recognition needs is loaded: a model
/// that cannot be loaded answers with an error instead), or when there is no window to decode.
/// The job's diarization waits for it, so a job whose recognition model is refused spends no GPU
/// time on diarization first. Fired at most once; a job that fails before it never fires it.
#[derive(Debug, Clone, Default)]
pub(crate) struct Decoding(Arc<std::sync::Mutex<Option<tokio::sync::oneshot::Sender<()>>>>);

impl Decoding {
    /// A signal and the receiver that resolves when it fires (and errs when it is dropped
    /// unfired).
    #[must_use]
    pub(crate) fn channel() -> (Self, tokio::sync::oneshot::Receiver<()>) {
        let (tx, rx) = tokio::sync::oneshot::channel();
        (Self(Arc::new(std::sync::Mutex::new(Some(tx)))), rx)
    }

    /// Fires the signal, once.
    pub(crate) fn fire(&self) {
        let sender = self
            .0
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .take();
        if let Some(sender) = sender {
            // A receiver that is gone (the job ended) does not need it.
            let _ = sender.send(());
        }
    }
}

/// How a job was routed, with what is needed to report it.
struct Verdict {
    reason: String,
    /// The language Whisper identified, when the route needed it.
    lid: Option<LanguageScore>,
    /// The language the request named.
    named: Option<String>,
}

/// A request, read and routed as far as the request alone allows.
#[derive(Debug)]
pub(crate) struct Accepted {
    opts: AsrOptions,
    want: Want,
    first: First,
    /// The on-demand Whisper model the request chose for a route that settles on Whisper
    /// (`AsrOptions.whisper_model`); `None` for the slot's.
    whisper_on: Option<usize>,
    /// `AsrOptions.align_languages`: the languages whose words are re-timed when served.
    align_languages: Vec<String>,
    /// `AsrOptions.deployment_choice`: the model the route settles on is the deployment's
    /// choice, which the card keeps when idle.
    deployment_choice: bool,
    /// The VAD scan the ingest started while the recording was decoding, when it did.
    pub(crate) scan: Option<PlannedScan>,
}

impl Accepted {
    /// The languages the request lists for forced alignment.
    #[must_use]
    pub(crate) fn align_languages(&self) -> &[String] {
        &self.align_languages
    }

    /// Carries the scan the ingest started, which `run` follows instead of scanning.
    #[must_use]
    pub(crate) fn with_scan(mut self, scan: Option<PlannedScan>) -> Self {
        self.scan = scan;
        self
    }
}

/// What recognition produced.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Transcript {
    /// The language decoded in (asked for or detected).
    pub language: String,
    /// Every window's segments, in order.
    pub segments: Vec<pb::Segment>,
    /// Why this model ran: `Provenance.asr_routing_reason`.
    pub reason: String,
    /// The task the decoder ran (`Provenance.asr_task`).
    pub task: pb::AsrTask,
    /// What the transcript is reported under when a Parakeet or an on-demand Whisper model made
    /// it; `None` for the Whisper model the recogniser was installed with.
    pub served: Option<Served>,
    /// What the recogniser did not do as asked (`Provenance.asr_warnings`).
    pub warnings: Vec<String>,
}

/// The Whisper model, its language identification, the Parakeet models and the VAD the windows
/// are planned from.
pub struct Recogniser {
    backend: Arc<dyn AsrBackend>,
    lid: Arc<dyn LanguageIdentifier>,
    vad: Arc<VadPool>,
    parakeet: Arc<HotList<ParakeetModel>>,
    on_demand: Arc<HotList<WhisperModel>>,
    settings: LidSettings,
}

impl std::fmt::Debug for Recogniser {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Recogniser").finish_non_exhaustive()
    }
}

async fn blocking<T: Send + 'static>(
    f: impl FnOnce() -> Result<T, EngineError> + Send + 'static,
) -> Result<T, EngineError> {
    tokio::task::spawn_blocking(f)
        .await
        .map_err(|e| EngineError::Internal(format!("a blocking task failed: {e}")))?
}

/// Every window `backend` cuts from a job's whole recording: its planner is fed the job's VAD
/// frames once, on the blocking pool.
async fn plan_whole(
    backend: &dyn AsrBackend,
    run: &Run,
    frames: &Arc<VadFrames>,
) -> Result<Vec<WindowSpec>, EngineError> {
    let (frames, pcm) = (Arc::clone(frames), Arc::clone(&run.pcm));
    let mut planner = backend.planner(&run.opts);
    blocking(move || {
        let len = pcm.watermark();
        let mut windows = planner.push(&frames, len);
        windows.extend(planner.finish(len));
        Ok(windows)
    })
    .await
}

fn segment(s: &Segment) -> pb::Segment {
    pb::Segment {
        text: s.text.clone(),
        start_s: s.start_s,
        end_s: s.end_s,
        words: s
            .words
            .iter()
            .map(|w| pb::Word {
                word: w.text.clone(),
                start_s: w.start_s,
                end_s: w.end_s,
                probability: f64::from(w.probability),
            })
            .collect(),
    }
}

impl Recogniser {
    /// A recogniser over a loaded Whisper backend, which also identifies languages.
    #[must_use]
    pub fn new(
        backend: Arc<dyn AsrBackend>,
        lid: Arc<dyn LanguageIdentifier>,
        vad: Arc<VadPool>,
    ) -> Self {
        Self {
            backend,
            lid,
            vad,
            parakeet: Arc::default(),
            on_demand: Arc::default(),
            settings: LidSettings::default(),
        }
    }

    /// Adds Parakeet models, the default first, and the language-ID settings that route to them.
    #[must_use]
    pub(crate) fn with_parakeet(
        mut self,
        models: Vec<ParakeetModel>,
        settings: LidSettings,
    ) -> Self {
        self.parakeet = Arc::new(HotList::new(models));
        self.settings = settings;
        self
    }

    /// The Parakeet models, which an install from the admin surface appends to while the engine
    /// runs (`asr::activate`).
    #[cfg(feature = "parakeet")]
    #[must_use]
    pub(crate) fn parakeet_models(&self) -> Arc<HotList<ParakeetModel>> {
        Arc::clone(&self.parakeet)
    }

    /// What live sessions need of this recogniser, one source per family: the Whisper model,
    /// then the default Parakeet model when one is loaded (a live session asks for a family,
    /// never a model). Each carries the Whisper language identification and the VAD pool the
    /// sessions' endpointers lease models from.
    #[must_use]
    pub(crate) fn live_sources(&self) -> Vec<crate::live_asr::LiveAsrSource> {
        let parakeet = self.parakeet.first().map(|m| Arc::clone(&m.backend));
        std::iter::once((Arc::clone(&self.backend), Some(self.live_whisper())))
            .chain(parakeet.map(|p| (p, None)))
            .map(|(backend, whisper)| crate::live_asr::LiveAsrSource {
                backend,
                identifier: Arc::clone(&self.lid),
                vad: Arc::clone(&self.vad),
                whisper,
            })
            .collect()
    }

    /// The Whisper model a live session decodes and identifies on, for the model it names (the
    /// deployment's chosen offline model, the token's `wm`): that model, the slot's or one served
    /// on demand; the slot's for a session that names none or a model the engine does not serve
    /// (logged). Live captions so run on the model the app chose, with no restart, and a file that
    /// asks for another model by name does not move them.
    #[must_use]
    pub(crate) fn live_whisper(&self) -> ot_engine_live::asr::whisper::WhisperPick {
        let (slot, lid, on_demand) = (
            Arc::clone(&self.backend),
            Arc::clone(&self.lid),
            Arc::clone(&self.on_demand),
        );
        Arc::new(move |name: Option<&str>| {
            let named = name.filter(|n| *n != slot.descriptor().engine_id);
            let served = named
                .and_then(|n| on_demand.position(|m| m.engine_id() == n))
                .and_then(|i| on_demand.get(i));
            match (named, served) {
                (_, Some(m)) => (Arc::clone(&m.backend), Arc::clone(m.identifier())),
                (Some(n), None) => {
                    tracing::warn!(model = n, slot = %slot.descriptor().engine_id, "a live session names a Whisper model the engine does not serve; it runs on the slot's");
                    (Arc::clone(&slot), Arc::clone(&lid))
                }
                (None, None) => (Arc::clone(&slot), Arc::clone(&lid)),
            }
        })
    }

    /// The Whisper model.
    #[must_use]
    pub(crate) fn descriptor(&self) -> &ModelDescriptor {
        self.backend.descriptor()
    }

    /// The model a route settled on is the deployment's choice: the card keeps it when idle
    /// (`AsrBackend::keep`), one per family; a model a file named never reaches here.
    fn keep(&self, target: Target) -> Result<(), EngineError> {
        match target {
            Target::Whisper => self.backend.keep(),
            Target::WhisperOn(index) => self.on_demand_model(index)?.backend.keep(),
            Target::Parakeet(index) => self.parakeet_model(index)?.backend.keep(),
        }
        Ok(())
    }

    /// Whether the model a route settled on biases decoding with hotwords.
    fn boosts_vocabulary(&self, target: Target) -> Result<bool, EngineError> {
        Ok(match target {
            Target::Whisper => self.backend.capabilities().vocabulary_boost,
            Target::WhisperOn(index) => {
                self.on_demand_model(index)?
                    .backend
                    .capabilities()
                    .vocabulary_boost
            }
            Target::Parakeet(index) => {
                self.parakeet_model(index)?
                    .backend
                    .capabilities()
                    .vocabulary_boost
            }
        })
    }

    /// The loaded Parakeet models' descriptors (as [`Self::parakeet_descriptors`]) and whether
    /// each biases decoding with hotwords, from one snapshot of the list, so a model loaded or
    /// removed meanwhile cannot shift one against the other.
    fn parakeet_routing(&self) -> (Vec<ModelDescriptor>, Vec<bool>) {
        self.parakeet
            .snapshot()
            .iter()
            .map(|m| {
                (
                    m.backend.descriptor().clone(),
                    m.backend.capabilities().vocabulary_boost,
                )
            })
            .unzip()
    }

    /// Reads a request and settles what the request alone settles.
    ///
    /// # Errors
    ///
    /// `INVALID_ARGUMENT` for options this engine does not serve or a request for a model or a
    /// task it cannot give; `FAILED_PRECONDITION` for a model it does not serve when the request
    /// forbids another; `FAILED_PRECONDITION` (`exceeds_vram_budget`, not retryable) when the
    /// Whisper model could not be placed under the VRAM budget whatever else is evicted, which is
    /// told before the job decodes or diarizes anything. A request that names an on-demand Whisper model is admitted
    /// against that model instead.
    pub(crate) fn accept(&self, req: &pb::AsrOptions) -> Result<Accepted, EngineError> {
        let Ask { opts, want } = route::ask(req)?;
        let mut whisper_on = None;
        let first = match self.on_demand_index(&want.model) {
            Some(index) => {
                let model = self.on_demand_model(index)?;
                model.backend.admit()?;
                family::on_demand(&want, model.backend.descriptor(), index)?
            }
            None if self.parakeet.is_withdrawn(|m| m.engine_id() == want.model) => {
                family::not_served(
                    &format!("model {:?}", want.model),
                    self.descriptor(),
                    want.reroute,
                )?
            }
            None => {
                let served = self.on_demand_index(&want.whisper);
                whisper_on = family::whisper_choice(&want, self.descriptor(), served)?;
                let chosen = whisper_on.map(|i| self.on_demand_model(i)).transpose()?;
                let whisper = chosen.as_ref().map_or(&self.backend, |m| &m.backend);
                whisper.admit()?;
                let (parakeet, parakeet_boost) = self.parakeet_routing();
                let parakeet: Vec<&ModelDescriptor> = parakeet.iter().collect();
                let boost = family::Boost {
                    whisper: whisper.capabilities().vocabulary_boost,
                    parakeet: &parakeet_boost,
                };
                family::first(&want, whisper.descriptor(), &parakeet, boost)?
            }
        };
        Ok(Accepted {
            opts,
            want,
            first,
            whisper_on,
            align_languages: req.align_languages.clone(),
            deployment_choice: req.deployment_choice,
            scan: None,
        })
    }

    /// The hook that starts the VAD scan of `job`'s spool as the decoder creates it, planning
    /// the Whisper windows as it goes, and what hands the running scan on
    /// (`Accepted::with_scan`).
    #[must_use]
    pub(crate) fn early_scan(
        &self,
        cancel: CancellationToken,
        job: &Accepted,
    ) -> (PcmTap, EarlyScan) {
        self.vad.early(cancel, self.backend.planner(&job.opts))
    }

    /// Recognises a finished recording. Records the `vad` and `asr` stage times on the job.
    ///
    /// # Errors
    ///
    /// The backend's refusal of the options (`INVALID_ARGUMENT`), a language Parakeet lacks when
    /// the request forbids another model, a full queue (`RESOURCE_EXHAUSTED`), cancellation, or
    /// a failure of the VAD or a model. A failure of the VAD is the job's error whenever it
    /// fails, as when recognition waited for the scan (`stream`).
    ///
    /// `decoding` is fired once the first window is answered ([`Decoding`]).
    pub(crate) async fn run(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn JobPcm>,
        job: Accepted,
        decoding: Decoding,
    ) -> Result<Transcript, EngineError> {
        let Accepted {
            opts,
            want,
            first,
            whisper_on,
            scan,
            deployment_choice,
            ..
        } = job;
        let mut plan = match scan {
            Some(scan) => PlanStream::new(scan),
            None => self.scan_now(ctx, &pcm, &opts),
        };
        let run = Run {
            ctx: ctx.clone(),
            pcm,
            opts,
            decoding,
        };
        match self
            .recognise(run, want, (first, whisper_on, deployment_choice), &mut plan)
            .await
        {
            Ok(transcript) => {
                ctx.meter.add_stage(StageName::Asr, plan.asr_seconds());
                Ok(transcript)
            }
            Err(e) => Err(plan.prefer_scan_error(ctx, e).await),
        }
    }

    /// Scans the finished recording now, planning the Whisper windows as it goes.
    fn scan_now(&self, ctx: &JobCtx, pcm: &Arc<dyn JobPcm>, opts: &AsrOptions) -> PlanStream {
        let (feed, windows) = PlanFeed::channel(self.backend.planner(opts));
        let (vad, pcm, cancel) = (Arc::clone(&self.vad), Arc::clone(pcm), ctx.cancel.clone());
        let task = tokio::task::spawn_blocking(move || vad.scan(&*pcm, &cancel, Some(feed)));
        PlanStream::new(PlannedScan { task, windows })
    }

    /// The route, then the transcript of the model it settled on: a route to Whisper runs the
    /// on-demand model the request chose (`whisper_on`) when it chose one. For a job that runs the
    /// deployment's choice (`deployment_choice`) that model is the one the card keeps.
    async fn recognise(
        &self,
        run: Run,
        want: Want,
        (first, whisper_on, deployment_choice): (First, Option<usize>, bool),
        plan: &mut PlanStream,
    ) -> Result<Transcript, EngineError> {
        let hotwords = want.hotwords;
        let lid_model = self.identifier(whisper_on)?;
        let (choice, lid) = self
            .settle(&run.ctx, &run.pcm, plan, (first, &lid_model))
            .await?;
        let target = match (choice.target, whisper_on) {
            (Target::Whisper, Some(index)) => Target::WhisperOn(index),
            (target, _) => target,
        };
        let verdict = Verdict {
            reason: choice.reason,
            lid,
            named: want.language,
        };
        let run = match (target, choice.redetect) {
            (Target::Whisper | Target::WhisperOn(_), true) => Run {
                opts: AsrOptions {
                    language: None,
                    ..run.opts
                },
                ..run
            },
            _ => run,
        };
        if deployment_choice {
            self.keep(target)?;
        }
        let boosts = self.boosts_vocabulary(target)?;
        let mut transcript = match target {
            Target::Whisper => self.whisper(run, plan, verdict).await?,
            Target::WhisperOn(index) => {
                let frames = plan.finish(&run.ctx).await?;
                self.whisper_on(run, &frames, index, verdict).await?
            }
            Target::Parakeet(index) => {
                let frames = plan.finish(&run.ctx).await?;
                self.parakeet(run, &frames, index, verdict).await?
            }
        };
        if family::vocabulary_dropped(hotwords, boosts) {
            transcript
                .warnings
                .push(family::WARN_VOCABULARY_NOT_APPLIED.to_owned());
        }
        Ok(transcript)
    }

    /// The route, with the language identified when the request left that open: on the first
    /// windows as soon as they hold the probes detection reads; a route to Parakeet waits for
    /// the whole plan for its probes spread over the recording.
    async fn settle(
        &self,
        ctx: &JobCtx,
        pcm: &Arc<dyn JobPcm>,
        plan: &mut PlanStream,
        (first, identifier): (First, &Arc<dyn LanguageIdentifier>),
    ) -> Result<(Choice, Option<LanguageScore>), EngineError> {
        let probe = match first {
            First::Done(choice) => return Ok((choice, None)),
            First::Probe(probe) => probe,
        };
        let probes = plan.probes(ctx, &**identifier, true).await?;
        if plan.windows().is_empty() {
            // No speech to identify; whatever transcribes it finds none.
            let choice = Choice {
                target: Target::Whisper,
                reason: family::LID_LOW_CONFIDENCE.to_owned(),
                redetect: false,
            };
            return Ok((choice, None));
        }
        let lid = identify_with(identifier, ctx, pcm, probes).await?;
        let model = self.parakeet_model(probe.parakeet())?;
        let min = self.settings.min_confidence;
        let mut choice = family::after_probe(&probe, &lid, model.backend.descriptor(), min)?;
        if matches!(choice.target, Target::Parakeet(_)) {
            plan.finish(ctx).await?;
            if self
                .recheck(
                    (ctx, pcm),
                    identifier,
                    plan.windows(),
                    model.backend.descriptor(),
                )
                .await?
            {
                choice = Choice {
                    target: Target::Whisper,
                    reason: family::LID_RECHECK.to_owned(),
                    redetect: true,
                };
            }
        }
        Ok((choice, Some(lid)))
    }

    /// The Parakeet model at `index`; `first` only names an index of the models it was given,
    /// and the list is never reordered (a model removed since the job was accepted is not served).
    fn parakeet_model(&self, index: usize) -> Result<Arc<ParakeetModel>, EngineError> {
        self.parakeet.get(index).ok_or_else(|| {
            EngineError::FailedPrecondition(format!("Parakeet model {index} was removed"))
        })
    }

    /// Whether probes spread over the recording say the language is not the model's.
    async fn recheck(
        &self,
        (ctx, pcm): (&JobCtx, &Arc<dyn JobPcm>),
        identifier: &Arc<dyn LanguageIdentifier>,
        windows: &[WindowSpec],
        model: &ModelDescriptor,
    ) -> Result<bool, EngineError> {
        let n = usize::try_from(self.settings.verify_probes).unwrap_or(0);
        if n == 0 || windows.len() <= n {
            return Ok(false);
        }
        let mut found = Vec::with_capacity(n);
        for i in 1..=n {
            let at = windows.len() * i / (n + 1);
            found.push(identify_with(identifier, ctx, pcm, windows[at..].to_vec()).await?);
        }
        Ok(family::contradicts(
            model,
            &found,
            self.settings.min_confidence,
        ))
    }

    /// The language identification a route uses: the chosen on-demand Whisper model's, so the
    /// slot's model is not needed for the job, else the slot's.
    fn identifier(
        &self,
        whisper_on: Option<usize>,
    ) -> Result<Arc<dyn LanguageIdentifier>, EngineError> {
        Ok(match whisper_on {
            Some(index) => Arc::clone(self.on_demand_model(index)?.identifier()),
            None => Arc::clone(&self.lid),
        })
    }

    /// Whisper's identification of the language of `probes`, laid end to end.
    async fn identify(
        &self,
        ctx: &JobCtx,
        pcm: &Arc<dyn JobPcm>,
        probes: Vec<WindowSpec>,
    ) -> Result<LanguageScore, EngineError> {
        identify_with(&self.lid, ctx, pcm, probes).await
    }

    async fn whisper(
        &self,
        run: Run,
        plan: &mut PlanStream,
        verdict: Verdict,
    ) -> Result<Transcript, EngineError> {
        let Verdict { reason, lid, .. } = verdict;
        let mut warnings = Vec::new();
        let language = match (&run.opts.language, lid) {
            // The descriptor's rule: an English-only model decodes English, unidentified, and
            // whatever else was asked for is reported.
            _ if self.descriptor().english_only => {
                let (code, warning) = family::english_only_language(run.opts.language.as_deref());
                warnings.extend(warning);
                code
            }
            (Some(code), _) => code.clone(),
            (None, Some(found)) => found.code,
            (None, None) => {
                let probes = plan.probes(&run.ctx, &*self.lid, false).await?;
                self.identify(&run.ctx, &run.pcm, probes).await?.code
            }
        };
        let run = Run {
            opts: AsrOptions {
                language: Some(language.clone()),
                ..run.opts
            },
            ..run
        };
        let task = match run.opts.task {
            Task::Translate => pb::AsrTask::Translate,
            Task::Transcribe => pb::AsrTask::Transcribe,
        };
        let segments = self.decode_streamed(run, plan).await?;
        Ok(Transcript {
            language,
            segments,
            reason,
            task,
            served: None,
            warnings,
        })
    }

    async fn parakeet(
        &self,
        run: Run,
        frames: &Arc<VadFrames>,
        index: usize,
        verdict: Verdict,
    ) -> Result<Transcript, EngineError> {
        let Verdict { reason, lid, named } = verdict;
        let model = self.parakeet_model(index)?;
        // The language the request named, else the one identified.
        let language = named
            .or_else(|| lid.map(|found| found.code))
            .ok_or_else(|| EngineError::Internal("Parakeet ran with no language".into()))?;
        let run = Run {
            opts: AsrOptions {
                language: Some(language.clone()),
                ..run.opts
            },
            ..run
        };
        let windows = plan_whole(model.backend.as_ref(), &run, frames).await?;
        let segments = self.decode(run, &model.backend, windows).await?;
        Ok(Transcript {
            language,
            segments,
            reason,
            // Parakeet only transcribes: `family` routes a translation to Whisper.
            task: pb::AsrTask::Transcribe,
            served: Some(model.served.clone()),
            warnings: Vec::new(),
        })
    }

    async fn decode(
        &self,
        run: Run,
        backend: &Arc<dyn AsrBackend>,
        windows: Vec<WindowSpec>,
    ) -> Result<Vec<pb::Segment>, EngineError> {
        let Run {
            ctx,
            pcm,
            opts,
            decoding,
        } = run;
        let n = windows.len();
        if n == 0 {
            decoding.fire();
            return Ok(Vec::new());
        }
        // Room for every window: the runner thread never waits on this job's reader. The
        // spool goes to the backend, which reads each window as its lane admits it (a backend
        // without that reads them in the call, hence the blocking pool).
        let (sink, mut stream) = window_channel(n);
        let (backend, job) = (Arc::clone(backend), ctx.clone());
        let spool: Arc<dyn PcmRead> = pcm;
        blocking(move || {
            backend
                .submit_shared(&job, spool, &opts, Submission { windows, sink })
                .map_err(EngineError::from)
        })
        .await?;
        let segments = in_window_order(&mut stream, n, &ctx, &decoding).await;
        if ctx.cancel.is_cancelled() {
            return Err(EngineError::Cancelled);
        }
        segments
    }
}

/// `lid`'s identification of the language of `probes`, laid end to end.
async fn identify_with(
    lid: &Arc<dyn LanguageIdentifier>,
    ctx: &JobCtx,
    pcm: &Arc<dyn JobPcm>,
    probes: Vec<WindowSpec>,
) -> Result<LanguageScore, EngineError> {
    let (lid, ctx, pcm) = (Arc::clone(lid), ctx.clone(), Arc::clone(pcm));
    let found = blocking(move || {
        lid.detect(&ctx, PcmSource::Host(&*pcm), &probes)
            .map_err(EngineError::from)
    })
    .await?;
    found
        .into_iter()
        .next()
        .and_then(|scores| scores.into_iter().next())
        .ok_or_else(|| EngineError::Internal("language detection answered nothing".into()))
}

/// Reads a job's `n` window results off `stream` and returns their segments in window order.
///
/// `AsrBackend::submit` sends results "in any order, tagged with their index", and Parakeet
/// does (its waiter threads finish slices as the device does), so this is the job's reorder
/// buffer ([`InOrder`]). It holds at most `n` results, the capacity the channel already has.
async fn in_window_order(
    stream: &mut WindowStream,
    n: usize,
    ctx: &JobCtx,
    decoding: &Decoding,
) -> Result<Vec<pb::Segment>, EngineError> {
    let mut order = InOrder::default();
    while let Some(outcome) = stream.recv().await {
        order.take(outcome, n, ctx, decoding)?;
    }
    order.finish(n, ctx)
}

#[cfg(test)]
mod tests;
