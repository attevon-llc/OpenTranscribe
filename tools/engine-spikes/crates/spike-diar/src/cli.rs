//! Command-line values shared by the speakrs spikes.

use clap::ValueEnum;

/// Which speakrs CUDA mode to run (README "Choosing a mode").
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum, serde::Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum ModeArg {
    /// 1 s segmentation step.
    Cuda,
    /// 2 s step: faster, coarser speaker-change times.
    CudaFast,
}

/// Arithmetic of a CUDA stage. Maps to `speakrs::inference::CudaMath`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum, serde::Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum MathArg {
    /// Full FP32.
    Fp32,
    /// TF32 tensor-core multiplies (Ampere and newer).
    Tf32,
}

impl ModeArg {
    /// Stable label used in file names and result JSON.
    #[must_use]
    pub fn label(self) -> &'static str {
        match self {
            Self::Cuda => "cuda",
            Self::CudaFast => "cuda-fast",
        }
    }
}

impl MathArg {
    /// Stable label used in file names and result JSON.
    #[must_use]
    pub fn label(self) -> &'static str {
        match self {
            Self::Fp32 => "fp32",
            Self::Tf32 => "tf32",
        }
    }
}
