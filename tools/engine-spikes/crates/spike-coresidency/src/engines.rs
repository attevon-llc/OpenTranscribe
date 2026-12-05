//! Loading and running the engines the spike puts in one process.

use std::path::PathBuf;
use std::time::Instant;

use scriptrs::{LongFormTranscriptionPipeline, ModelBundle, ParakeetDeployment};
use spike_common::{Result, SpikeError};
use spike_diar::cli::{MathArg, ModeArg};
use spike_diar::engine::{Diarizer, EngineConfig, build_pipeline};

/// Where each engine finds its models; `None` downloads the engine's pinned snapshot.
#[derive(Debug, Clone, Default)]
pub struct ModelDirs {
    /// speakrs model directory.
    pub speakrs: Option<PathBuf>,
    /// scriptrs native bundle directory (Parakeet v2).
    pub parakeet: Option<PathBuf>,
}

/// speakrs in `cuda` mode, FP32 segmentation, TF32 embedding.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] when models or the backend cannot load.
pub fn load_speakrs(dirs: &ModelDirs) -> Result<Diarizer> {
    build_pipeline(&EngineConfig {
        mode: ModeArg::Cuda,
        segmentation_math: MathArg::Fp32,
        embedding_math: MathArg::Tf32,
        models_dir: dirs.speakrs.clone(),
    })
}

/// scriptrs' long-form Parakeet v2 pipeline on native CUDA.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] when the weights or the CUDA backend cannot load.
pub fn load_parakeet(dirs: &ModelDirs) -> Result<LongFormTranscriptionPipeline> {
    let deployment = ParakeetDeployment::v2();
    let bundle = match &dirs.parakeet {
        Some(dir) => ModelBundle::from_native_dir(dir, deployment),
        None => ModelBundle::from_pretrained_native(deployment)
            .map_err(|e| SpikeError::engine("scriptrs model download", e))?,
    };
    LongFormTranscriptionPipeline::from_bundle(bundle)
        .map_err(|e| SpikeError::engine("scriptrs pipeline", e))
}

/// One speakrs run over `audio`; returns the wall seconds.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] on an inference failure.
pub fn run_speakrs(pipeline: &mut Diarizer, audio: &[f32]) -> Result<f64> {
    let started = Instant::now();
    pipeline
        .run(audio)
        .map_err(|e| SpikeError::engine("speakrs run", e))?;
    Ok(started.elapsed().as_secs_f64())
}

/// One scriptrs long-form run over `audio`; returns the wall seconds.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] on an inference failure.
pub fn run_parakeet(pipeline: &LongFormTranscriptionPipeline, audio: &[f32]) -> Result<f64> {
    let started = Instant::now();
    pipeline
        .run(audio)
        .map_err(|e| SpikeError::engine("scriptrs run", e))?;
    Ok(started.elapsed().as_secs_f64())
}

/// CTranslate2 Whisper through ct2rs.
#[cfg(feature = "ct2")]
pub mod ct2 {
    use std::path::Path;

    use super::{Instant, Result, SpikeError};

    /// Loaded Whisper model.
    pub use ct2rs::Whisper;

    /// Load a CTranslate2 Whisper model directory on the target card (device index 0).
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Engine`] when the model cannot be loaded.
    pub fn load(model_dir: &Path) -> Result<Whisper> {
        let config = ct2rs::Config {
            device: ct2rs::Device::CUDA,
            compute_type: ct2rs::ComputeType::FLOAT16,
            ..ct2rs::Config::default()
        };
        Whisper::new(model_dir, config).map_err(|e| SpikeError::engine("ct2rs Whisper load", e))
    }

    /// Transcribe the first 30 s window of `audio` once; returns the wall seconds.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Engine`] when generation fails.
    pub fn run(model: &Whisper, audio: &[f32]) -> Result<f64> {
        let window = &audio[..audio.len().min(model.n_samples())];
        let started = Instant::now();
        model
            .generate(window, None, false, &ct2rs::WhisperOptions::default())
            .map_err(|e| SpikeError::engine("ct2rs Whisper generate", e))?;
        Ok(started.elapsed().as_secs_f64())
    }
}
