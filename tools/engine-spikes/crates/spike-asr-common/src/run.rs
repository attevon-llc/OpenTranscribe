//! Start/finish bracket every GPU spike uses: GPU-0 guard, then NVML sampling around the run.

use crate::gpu_guard::{GpuTarget, GuardError};
use crate::result::SpikeResult;
use crate::vram::{DEFAULT_INTERVAL, SamplerError, VramSampler};

/// Why a GPU run could not start.
#[derive(Debug, thiserror::Error)]
pub enum RunError {
    /// The GPU-0 guard refused.
    #[error(transparent)]
    Guard(#[from] GuardError),
    /// NVML sampling could not start.
    #[error(transparent)]
    Sampler(#[from] SamplerError),
}

/// A guarded, VRAM-sampled GPU run.
pub struct GpuRun {
    /// The physical GPU the guard accepted.
    pub target: GpuTarget,
    sampler: VramSampler,
}

impl GpuRun {
    /// Applies the guard and starts sampling at 100 ms. Call before any CUDA call.
    ///
    /// # Errors
    /// [`RunError`] when the guard refuses or NVML is unavailable.
    pub fn begin() -> Result<Self, RunError> {
        let target = GpuTarget::from_env()?;
        let sampler = VramSampler::start(target.physical_index, DEFAULT_INTERVAL)?;
        Ok(Self { target, sampler })
    }

    /// Stops sampling and stores floor and peak in `result`.
    pub fn finish(self, result: &mut SpikeResult) {
        result.vram = Some(self.sampler.stop());
    }
}
