//! The card guard of the GPU subcommands: ordinal 0 of `CUDA_VISIBLE_DEVICES`, which must name
//! allowed cards only and never GPU 0 (root CLAUDE.md: GPU 0 runs unrelated work).

use ot_whisper::kernels::WhisperRuntime;

/// Why no runtime was opened.
#[derive(Debug, thiserror::Error)]
pub(crate) enum GpuError {
    /// `CUDA_VISIBLE_DEVICES` is unset or names GPU 0.
    #[error("refused: set CUDA_VISIBLE_DEVICES to allowed cards only, never GPU 0 (got {0:?})")]
    Refused(String),
    /// The runtime did not open.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
}

/// Whether `visible` (a `CUDA_VISIBLE_DEVICES` value) names allowed cards only.
#[must_use]
pub(crate) fn allowed(visible: &str) -> bool {
    !visible.trim().is_empty()
        && visible
            .split(',')
            .map(str::trim)
            .all(|card| card != "0" && card.parse::<u32>().is_ok())
}

/// The runtime on ordinal 0 of the visible cards.
///
/// # Errors
///
/// [`GpuError::Refused`] before any driver call when the selection is not allowed; the driver's
/// error when the runtime does not open.
pub(crate) fn open_runtime() -> Result<WhisperRuntime, GpuError> {
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    if !allowed(&visible) {
        return Err(GpuError::Refused(visible));
    }
    Ok(WhisperRuntime::open(0, cudakit::Options::default())?)
}

#[cfg(test)]
mod tests {
    use super::allowed;

    #[test]
    fn gpu_zero_unset_and_junk_are_refused() {
        for visible in ["", " ", "0", "1,0", "0,2", "x", "1;rm"] {
            assert!(!allowed(visible), "{visible:?}");
        }
        for visible in ["1", "2", "1,2", " 1 "] {
            assert!(allowed(visible), "{visible:?}");
        }
    }
}
