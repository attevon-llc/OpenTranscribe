//! The card guard of the GPU subcommands: ordinal 0 of `CUDA_VISIBLE_DEVICES`, refusing the cards
//! the host forbids (`OT_FORBIDDEN_GPUS`, unset = none: `ot_engine_core::gpu_guard`).

use ot_whisper::kernels::WhisperRuntime;

/// Why no runtime was opened.
#[derive(Debug, thiserror::Error)]
pub(crate) enum GpuError {
    /// The visible cards include one the host forbids, or do not say which cards they are.
    #[error("{0}")]
    Refused(String),
    /// The runtime did not open.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
}

/// The runtime on ordinal 0 of the visible cards.
///
/// # Errors
///
/// [`GpuError::Refused`] before any driver call when the selection is not allowed; the driver's
/// error when the runtime does not open.
pub(crate) fn open_runtime() -> Result<WhisperRuntime, GpuError> {
    ot_engine_core::gpu_guard::check_visible_from_env().map_err(GpuError::Refused)?;
    Ok(WhisperRuntime::open(0, cudakit::Options::default())?)
}
