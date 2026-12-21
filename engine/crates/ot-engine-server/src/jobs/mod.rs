//! The job pipeline `JobsService.Submit` runs, built from what the registrations loaded.
//!
//! One pipeline serves every job: request and ingest ([`request`]), then speech recognition
//! beside diarization on the same decoded recording ([`work`]), then the `JobResult`
//! ([`assemble`]). A job asks for either part or both: `asr.family = EXTERNAL` with no
//! transcript is a diarization-only job (feature `jobs.diarize`), any other family needs a
//! recogniser (`jobs.asr`), and `diarization.enabled` needs the diarizer.
//!
//! Registrations put their parts into [`JobParts`]; `install` (called by `serve::bind` after
//! every registration) builds the pipeline from them. Assembly is `RAW` (recognition and
//! diarization returned side by side, the client assigns speakers; feature `jobs.assembly`) or
//! `ASSIGNED` (the engine returns the transcript with speakers assigned, [`assigned`]; feature
//! `jobs.assembly.assigned`); both are served with a recogniser.

pub mod assemble;
pub mod assigned;
mod recheck;
pub mod request;
pub mod work;

use std::sync::Arc;

use ot_engine_assemble::PunktTokenizer;
use ot_engine_core::dag::Pipeline;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::{RunnerHandle, SpeakerGender};
use ot_engine_proto::v1 as pb;

use crate::asr::Recogniser;
use crate::diar::{EmbedLimits, PipelineSizes};
use crate::ingest::Ingest;
use crate::routes::{Components, RouteCtx, RouteError};

/// The features a recogniser adds: speech recognition, the Whisper model a routed job names
/// (`AsrOptions.whisper_model`), the deployment's choice the card keeps
/// (`AsrOptions.deployment_choice`), and `RAW` and `ASSIGNED` assembly.
pub(crate) const ASR_FEATURES: [&str; 5] = [
    "jobs.asr",
    "jobs.asr.whisper_model",
    "jobs.asr.deployment_choice",
    "jobs.assembly",
    "jobs.assembly.assigned",
];

/// The diarizer's part: its runner and the provenance of its models.
pub struct DiarPart {
    /// The runner that owns the diarization models.
    pub runner: RunnerHandle,
    /// Where the diarization stage reports its real-time factor.
    pub metrics: Arc<EngineMetrics>,
    /// `diarization_*`, `engine_version`, `kernel_tier` and the embedding fields.
    pub provenance: pb::Provenance,
    /// The gender model, when one is loaded: a job with `request_gender` gets
    /// `speaker_gender` (feature `jobs.gender`).
    pub gender: Option<SpeakerGender>,
    /// How a span is cut to the speaker model's window, for the acoustic re-check's embeddings.
    pub window_rule: WindowRule,
    /// Bounds of one embedding request.
    pub embed: EmbedLimits,
}

impl std::fmt::Debug for DiarPart {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DiarPart")
            .field("provenance", &self.provenance)
            .finish_non_exhaustive()
    }
}

/// The recogniser's part.
pub struct AsrPart {
    /// The loaded model, its language identification and VAD.
    pub recogniser: Arc<Recogniser>,
    /// `Provenance.asr_provider`.
    pub provider: String,
    /// `Provenance.asr_model`: the model id and its revision.
    pub model: String,
    /// The word aligners served, by language (possibly none).
    pub align: Arc<crate::align::Alignment>,
}

impl std::fmt::Debug for AsrPart {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AsrPart")
            .field("provider", &self.provider)
            .field("model", &self.model)
            .finish_non_exhaustive()
    }
}

/// What the registrations contribute to the job pipeline.
#[derive(Default)]
pub struct JobParts {
    /// Diarization, when the diarization models are loaded.
    pub diar: Option<DiarPart>,
    /// Speech recognition, when a recogniser is loaded.
    pub asr: Option<AsrPart>,
    /// Fetch and decode, shared by every job.
    pub ingest: Option<Arc<dyn Ingest>>,
    /// Edge capacities and worker counts.
    pub sizes: Option<PipelineSizes>,
    /// `engine_version` and `kernel_tier`, stamped on every result.
    pub base: pb::Provenance,
}

impl std::fmt::Debug for JobParts {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("JobParts")
            .field("diar", &self.diar.is_some())
            .field("asr", &self.asr.is_some())
            .field("base", &self.base)
            .finish_non_exhaustive()
    }
}

/// NLTK's English `punkt_tab` model, which splits the sentences of an assigned transcript.
///
/// Absent (`text.punkt_dir` empty, or no `english` directory under it) sentences are left whole,
/// as the Python pipeline did without the model; a model that is there and cannot be read is an
/// error, so a damaged file never turns into a different split unannounced.
fn load_punkt(ctx: &RouteCtx<'_>) -> Result<Option<Arc<PunktTokenizer>>, RouteError> {
    let root = &ctx.settings.config.text.punkt_dir;
    if root.is_empty() {
        return Ok(None);
    }
    let dir = std::path::Path::new(root).join("english");
    if !dir.is_dir() {
        tracing::warn!(
            dir = %dir.display(),
            "no punkt model: assigned transcripts keep their sentences whole"
        );
        return Ok(None);
    }
    Ok(Some(Arc::new(PunktTokenizer::from_dir(&dir)?)))
}

/// Builds the job pipeline from `components.jobs` and advertises what it serves. Nothing is
/// built when no registration contributed a diarizer or a recogniser.
///
/// # Errors
///
/// A registration set its own job pipeline beside the parts, or the parts lack their sizes.
pub(crate) fn install(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    let parts = std::mem::take(&mut components.jobs);
    if parts.diar.is_none() && parts.asr.is_none() {
        return Ok(());
    }
    if components.job_pipeline.is_some() {
        return Err("a registration set a job pipeline beside the diarizer or recogniser".into());
    }
    let sizes = parts
        .sizes
        .ok_or("the job pipeline's sizes were not registered")?;
    if parts.asr.is_some() {
        components.features.extend(ASR_FEATURES);
    }
    let serves_waveform = parts.ingest.as_ref().is_some_and(|i| i.serves_waveform());
    if serves_waveform && !components.features.contains(&"result.waveform") {
        components.features.push("result.waveform");
    }
    let work = work::WorkStage::new(&parts);
    let assemble = assemble::AssembleStage::new(&parts, load_punkt(ctx)?);
    let request = request::RequestStage::new(&parts);
    components.job_pipeline = Some(
        Pipeline::builder(
            Arc::clone(ctx.metrics),
            request,
            sizes.ingest_workers,
            sizes.head,
        )
        .then(work, sizes.diar_workers.max(1), sizes.decode_diar)
        .then(assemble, sizes.ingest_workers.max(1), sizes.diar_post)
        .finish(sizes.diar_post),
    );
    Ok(())
}
