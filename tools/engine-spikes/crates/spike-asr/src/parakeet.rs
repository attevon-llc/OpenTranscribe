//! scriptrs/Parakeet plumbing shared by `spike-parakeet` and the other scriptrs-based spikes:
//! model and precision selection, bundle loading, token to word conversion.

use std::path::Path;

use clap::ValueEnum;
use scriptrs::{ModelBundle, ParakeetDeployment, Precision, TimedToken};
use spike_asr_common::hyp::HypWord;
use spike_asr_common::words::tokens::{TokenIn, words_from_tokens};

/// Pin recorded in every result.
pub const SCRIPTRS_VERSION: &str = "=0.5.1";

/// Which Parakeet TDT 0.6B checkpoint.
#[derive(Debug, Clone, Copy, ValueEnum)]
pub enum ModelArg {
    /// English only (`parakeet-tdt-0.6b-v2`).
    V2,
    /// 25 European languages (`parakeet-tdt-0.6b-v3`).
    V3,
}

impl ModelArg {
    /// scriptrs deployment for the checkpoint.
    #[must_use]
    pub fn deployment(self) -> ParakeetDeployment {
        match self {
            Self::V2 => ParakeetDeployment::v2(),
            Self::V3 => ParakeetDeployment::v3(),
        }
    }

    /// Short label for result files.
    #[must_use]
    pub fn label(self) -> &'static str {
        match self {
            Self::V2 => "parakeet-tdt-0.6b-v2",
            Self::V3 => "parakeet-tdt-0.6b-v3",
        }
    }
}

/// Encoder GEMM precision. `int8` and `fp8` need the `model-<name>.safetensors` file written by
/// scriptrs' `quantize_native` example beside `model.safetensors`.
#[derive(Debug, Clone, Copy, ValueEnum)]
pub enum PrecisionArg {
    /// Default: FP16 weights, FP32 accumulation.
    Fp16,
    /// TF32 tensor cores.
    Tf32,
    /// NeMo-exact FP32.
    Fp32,
    /// INT8 weights dequantised to FP16.
    Int8,
    /// FP8 E4M3 (Ada or newer).
    Fp8,
}

impl PrecisionArg {
    /// The scriptrs precision.
    #[must_use]
    pub fn precision(self) -> Precision {
        match self {
            Self::Fp16 => Precision::Fp16,
            Self::Tf32 => Precision::Tf32,
            Self::Fp32 => Precision::Fp32,
            Self::Int8 => Precision::Int8,
            Self::Fp8 => Precision::Fp8,
        }
    }
}

/// Resolves a native bundle (`<dir>/parakeet-v2|v3/model.safetensors`, `<dir>/vad/*.safetensors`).
#[must_use]
pub fn bundle(models_dir: &Path, model: ModelArg, precision: PrecisionArg) -> ModelBundle {
    ModelBundle::from_native_dir(models_dir, model.deployment())
        .with_precision(precision.precision())
}

/// Parakeet tokens to words by the dialogrs rule.
#[must_use]
pub fn words(tokens: &[TimedToken]) -> Vec<HypWord> {
    let converted: Vec<TokenIn> = tokens
        .iter()
        .map(|t| TokenIn {
            text: t.text.clone(),
            start: t.start,
            end: t.end,
            confidence: t.confidence,
        })
        .collect();
    words_from_tokens(&converted)
}
