//! What can go wrong in a VAD scan.

use std::path::PathBuf;

use ot_engine_audio::spool::PcmError;

/// Why a scan or a model call failed.
#[derive(Debug, thiserror::Error)]
pub enum VadError {
    /// The PCM could not be read.
    #[error("VAD read: {0}")]
    Pcm(#[from] PcmError),
    /// A model was handed samples that are not whole frames.
    #[error("{0} samples are not a whole number of 512-sample frames")]
    PartialFrame(usize),
    /// The model file is missing, unreadable or not the pinned one.
    #[error("VAD model {path}: {reason}")]
    ModelFile {
        /// The file.
        path: PathBuf,
        /// What is wrong with it.
        reason: String,
    },
    /// The CUDA card, its kernels or a device call failed (`[vad] device = "cuda"`).
    #[error("VAD device: {0}")]
    Device(String),
    /// The model produced something unusable (a non-finite probability, a matrix shape mismatch).
    #[error("VAD runtime: {0}")]
    Runtime(String),
}
