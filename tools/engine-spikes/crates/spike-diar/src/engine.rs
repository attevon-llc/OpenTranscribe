//! speakrs construction shared by the spikes (compiled only with a CUDA feature).
//!
//! Docs: <https://docs.rs/speakrs/0.8.1> (`PipelineBuilder`, `RuntimeConfig`, `CudaMath`),
//! `avencera/speakrs/docs/cuda.md`. CUDA defaults: segmentation FP32 (TF32 moved the logits by up to
//! about 0.23 and worsened one VoxConverse file's DER), embedding TF32.

use std::path::PathBuf;

use serde::Serialize;
use speakrs::inference::CudaMath;
use speakrs::{
    DiarizationResult, ExecutionMode, OwnedDiarizationPipeline, PipelineBuilder, RuntimeConfig,
};

/// The loaded diarization pipeline type, re-exported so other spikes need not depend on speakrs.
pub use speakrs::OwnedDiarizationPipeline as Diarizer;
use spike_common::{Result, SpikeError};

use crate::cli::{MathArg, ModeArg};
use crate::hyp::HypTurn;

/// Map the CLI mode to speakrs'.
#[must_use]
pub fn execution_mode(mode: ModeArg) -> ExecutionMode {
    match mode {
        ModeArg::Cuda => ExecutionMode::Cuda,
        ModeArg::CudaFast => ExecutionMode::CudaFast,
    }
}

/// Map the CLI arithmetic to speakrs'.
#[must_use]
pub fn cuda_math(math: MathArg) -> CudaMath {
    match math {
        MathArg::Fp32 => CudaMath::Fp32,
        MathArg::Tf32 => CudaMath::Tf32,
    }
}

/// How to build the pipeline.
#[derive(Debug, Clone)]
pub struct EngineConfig {
    /// CUDA mode.
    pub mode: ModeArg,
    /// Segmentation arithmetic.
    pub segmentation_math: MathArg,
    /// Embedding arithmetic.
    pub embedding_math: MathArg,
    /// Local model directory; `None` downloads `avencera/speakrs-models` into the HF cache.
    pub models_dir: Option<PathBuf>,
}

/// Load the pipeline.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] when the models cannot be found or the CUDA backend cannot
/// start (no driver, device below `sm_75`, tier not compiled in).
pub fn build_pipeline(config: &EngineConfig) -> Result<OwnedDiarizationPipeline> {
    let mode = execution_mode(config.mode);
    let builder = match &config.models_dir {
        Some(dir) => PipelineBuilder::from_dir(dir, mode),
        None => PipelineBuilder::from_pretrained(mode),
    }
    .map_err(|e| SpikeError::engine("speakrs models", e))?;
    let runtime = RuntimeConfig::default()
        .with_cuda_segmentation_math(cuda_math(config.segmentation_math))
        .with_cuda_embedding_math(cuda_math(config.embedding_math));
    builder
        .runtime(runtime)
        .build()
        .map_err(|e| SpikeError::engine("speakrs pipeline", e))
}

/// One speaker centroid as written next to the RTTM (`<id>.centroids.json`).
#[derive(Debug, Serialize)]
pub struct CentroidOut {
    /// `SPEAKER_k`.
    pub label: String,
    /// L2-normalised mean embedding.
    pub embedding: Vec<f32>,
    /// Chunk embeddings averaged.
    pub chunk_count: usize,
    /// Total speech seconds of the speaker.
    pub speech_seconds: f64,
}

/// The inline centroids of a finished diarization (`DiarizationResult::speaker_centroids`).
#[must_use]
pub fn centroids(result: &DiarizationResult) -> Vec<CentroidOut> {
    result
        .speaker_centroids()
        .into_iter()
        .map(|c| CentroidOut {
            label: c.label,
            embedding: c.embedding,
            chunk_count: c.chunk_count,
            speech_seconds: c.speech_seconds,
        })
        .collect()
}

/// The result's merged segments (overlap kept, as `DiarizationResult::rttm` writes them) as
/// hypothesis turns.
#[must_use]
pub fn hyp_turns(result: &DiarizationResult) -> Vec<HypTurn> {
    result
        .segments
        .iter()
        .map(|s| HypTurn {
            start: s.start,
            end: s.end,
            speaker: s.speaker.clone(),
        })
        .collect()
}

/// Per-stage seconds `(segmentation, embedding)` of an inference run, when the build has
/// `stage-timings` and speakrs recorded them.
#[cfg(feature = "stage-timings")]
#[must_use]
pub fn stage_times(
    artifacts: &speakrs::pipeline::InferenceArtifacts,
) -> (Option<f64>, Option<f64>) {
    artifacts.stage_timings().map_or((None, None), |t| {
        (Some(t.segmentation_seconds), Some(t.embedding_seconds))
    })
}

/// Per-stage seconds are not recorded without the `stage-timings` feature.
#[cfg(not(feature = "stage-timings"))]
#[must_use]
pub fn stage_times(
    _artifacts: &speakrs::pipeline::InferenceArtifacts,
) -> (Option<f64>, Option<f64>) {
    (None, None)
}

/// Where and how one file's outputs are written.
#[derive(Debug)]
pub struct OutputSink<'a> {
    /// Output directory.
    pub dir: &'a std::path::Path,
    /// System label for the hypothesis (`speakrs-cuda-tf32`).
    pub system: &'a str,
    /// Provenance copied into every hypothesis.
    pub meta: &'a crate::hyp::SystemMeta,
}

impl OutputSink<'_> {
    /// Write `<id>.rttm`, `<id>.centroids.json` and the `ot-parity-hyp/v1` file `<id>.json`.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError`] on a filesystem or serialisation failure.
    pub fn write(
        &self,
        recording: &spike_common::manifest::Recording,
        result: &DiarizationResult,
    ) -> Result<()> {
        let id = &recording.recording_id;
        spike_common::result::write_atomic(
            &self.dir.join(format!("{id}.rttm")),
            result.rttm(id).as_bytes(),
        )?;
        write_json(
            &self.dir.join(format!("{id}.centroids.json")),
            &centroids(result),
        )?;
        let hypothesis = crate::hyp::Hypothesis::new(
            id,
            self.system.to_owned(),
            self.meta.clone(),
            &recording.sha256,
            recording.duration_s,
            hyp_turns(result),
        );
        write_json(&self.dir.join(format!("{id}.json")), &hypothesis)
    }
}

fn write_json(path: &std::path::Path, value: &impl Serialize) -> Result<()> {
    let text = serde_json::to_string(value).map_err(|source| SpikeError::Json {
        context: format!("serialise {}", path.display()),
        source,
    })?;
    spike_common::result::write_atomic(path, text.as_bytes())
}
