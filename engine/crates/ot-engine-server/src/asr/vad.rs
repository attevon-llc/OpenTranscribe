//! The speech probabilities Whisper's planner windows a recording by: a Silero scan of the
//! job's PCM on the blocking pool, from a small pool of loaded models (a model is built once and
//! reused across jobs, its state reset between recordings).

use std::sync::{Mutex, PoisonError};

use ot_engine_audio::spool::PcmRead;
use ot_engine_core::EngineError;
use ot_engine_vad::{DEFAULT_BLOCK_FRAMES, VadError, VadFrames, VadModel, VadScan};
use tokio_util::sync::CancellationToken;

/// Where VAD models come from.
pub trait VadSource: Send + Sync + 'static {
    /// A fresh model.
    ///
    /// # Errors
    ///
    /// The model file is missing or does not verify, or its runtime cannot start.
    fn load(&self) -> Result<Box<dyn VadModel>, VadError>;
}

/// Loaded models waiting for the next recording; at most `max_idle` are kept.
pub struct VadPool {
    source: Box<dyn VadSource>,
    idle: Mutex<Vec<Box<dyn VadModel>>>,
    max_idle: usize,
}

impl std::fmt::Debug for VadPool {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("VadPool")
            .field("max_idle", &self.max_idle)
            .finish_non_exhaustive()
    }
}

fn vad_error(e: VadError) -> EngineError {
    match e {
        VadError::ModelFile { .. } => EngineError::FailedPrecondition(e.to_string()),
        other => EngineError::Internal(format!("voice activity detection: {other}")),
    }
}

impl VadPool {
    /// A pool over `source` that loads one model now, so a model that cannot load is found at
    /// start and not on the first job.
    ///
    /// # Errors
    ///
    /// The first load's error.
    pub fn new(source: Box<dyn VadSource>, max_idle: usize) -> Result<Self, VadError> {
        let first = source.load()?;
        Ok(Self {
            source,
            idle: Mutex::new(vec![first]),
            max_idle: max_idle.max(1),
        })
    }

    /// Scans the whole of a finished recording. Blocking: run it on the blocking pool.
    ///
    /// # Errors
    ///
    /// `CANCELLED` when `cancel` fires; the model's or the read's failure otherwise.
    pub fn scan(
        &self,
        pcm: &dyn PcmRead,
        cancel: &CancellationToken,
    ) -> Result<VadFrames, EngineError> {
        let pooled = self
            .idle
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .pop();
        let model = match pooled {
            Some(m) => m,
            None => self.source.load().map_err(vad_error)?,
        };
        let mut scan = VadScan::new(model, DEFAULT_BLOCK_FRAMES);
        while !scan.is_finished() {
            if cancel.is_cancelled() {
                return Err(EngineError::Cancelled);
            }
            if scan.advance(pcm).map_err(vad_error)? == 0 && !scan.is_finished() {
                return Err(EngineError::Internal(
                    "the VAD scan found the recording still being written".into(),
                ));
            }
        }
        let (frames, model) = scan.into_parts();
        let mut idle = self.idle.lock().unwrap_or_else(PoisonError::into_inner);
        if idle.len() < self.max_idle {
            idle.push(model);
        }
        Ok(frames)
    }
}

/// Silero v6 from the model file faster-whisper 1.2.1 ships, run natively on the CPU.
#[derive(Debug)]
pub struct SileroFile {
    /// The `.onnx` file (checked against its pinned sha256 at every load).
    pub model: std::path::PathBuf,
}

impl VadSource for SileroFile {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        Ok(Box::new(ot_engine_vad::silero::SileroV6::load(
            &self.model,
        )?))
    }
}
