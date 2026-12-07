//! Loading speakrs once, through the VRAM ledger.
//!
//! This builds what speakrs' `PipelineBuilder::build` builds, but **keeps the models**, so one
//! weight copy serves diarization and `Embed` (wave-1 plan F4). There is no download path: the
//! models come from a provisioned directory (`ModelBundle::from_dir`), never `from_pretrained`,
//! and `speakrs` is built with its `online` feature off. `clone_shared` is never called: on CUDA
//! it loads a second copy.
//!
//! Every value that waits for an M0 row (lease sizes: S1; math: S4) arrives in [`LoadSpec`]
//! already resolved; the server refuses to start while one is pending.
//!
//! speakrs reads `SPEAKRS_CUDA_TUNE_FILE` from the process environment. Setting it from here
//! would be `unsafe` (edition 2024), so the deployment sets it, and [`load`] checks that it
//! names the configured file.

use std::path::{Path, PathBuf};

use ot_engine_gpu::{Governor, Lease, ModelId, Residency, VramProbe};
use speakrs::ExecutionMode;
use speakrs::inference::{EmbeddingModel, SegmentationModel};
use speakrs::models::{ModelBundle, required_model_files};
use speakrs::pipeline::{PipelineConfig, PldaTransform, RuntimeConfig, segmentation_step_seconds};

use crate::backend::DiarCapabilities;
use crate::error::DiarError;
use crate::speakrs_backend::SpeakrsBackend;

/// Execution mode of the loaded models.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// Native CUDA, 1 s segmentation step.
    Cuda,
    /// Native CUDA, 2 s step.
    CudaFast,
    /// Native CPU.
    Cpu,
}

impl Mode {
    const fn speakrs(self) -> ExecutionMode {
        match self {
            Self::Cuda => ExecutionMode::Cuda,
            Self::CudaFast => ExecutionMode::CudaFast,
            Self::Cpu => ExecutionMode::Cpu,
        }
    }

    /// The config spelling, reported in `/healthz` and provenance.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Cuda => "cuda",
            Self::CudaFast => "cuda-fast",
            Self::Cpu => "cpu",
        }
    }

    const fn is_cuda(self) -> bool {
        matches!(self, Self::Cuda | Self::CudaFast)
    }
}

/// Matrix-multiply precision of a model.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Math {
    /// Full fp32.
    Fp32,
    /// TensorFloat-32.
    Tf32,
}

impl Math {
    /// The config spelling.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Fp32 => "fp32",
            Self::Tf32 => "tf32",
        }
    }
}

/// Everything `load` needs, resolved from the engine configuration.
#[derive(Debug, Clone)]
pub struct LoadSpec {
    /// The model's config key, for the ledger.
    pub model: ModelId,
    /// The provisioned model directory.
    pub dir: PathBuf,
    /// Execution mode.
    pub mode: Mode,
    /// Segmentation math (`segmentation_math`).
    pub segmentation_math: Math,
    /// Embedding math (`embedding_math`, M0 row S4).
    pub embedding_math: Math,
    /// Capture CUDA graphs.
    pub graphs: bool,
    /// The tune file (M0 row S1); `None` when the file does not exist.
    pub tune_file: Option<PathBuf>,
    /// Weights lease, bytes (S1).
    pub weights_bytes: u64,
    /// Workspace lease, bytes (S1).
    pub workspace_bytes: u64,
    /// Pinned or lazy.
    pub residency: Residency,
}

/// What loading measured.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LoadReport {
    /// Device memory the load took beyond what it leased (measured minus leased), when the
    /// device could be probed. Exported as `ot_engine_vram_lease_error_bytes`.
    pub lease_error_bytes: Option<i64>,
    /// `SPEAKRS_CUDA_TUNE_FILE` named the configured tune file.
    pub tune_file_active: bool,
    /// The leases the backend holds, in bytes (weights, workspace).
    pub leased_bytes: (u64, u64),
}

/// The model files `mode` needs, relative to the model directory.
#[must_use]
pub fn required_files(mode: Mode) -> Vec<String> {
    required_model_files(mode.speakrs())
}

/// The files `mode` needs that are not in `dir`.
fn missing_files(dir: &Path, mode: Mode) -> Vec<String> {
    required_model_files(mode.speakrs())
        .into_iter()
        .filter(|f| !dir.join(f).is_file())
        .collect()
}

fn lease_error(governor: &dyn Governor, spec: &LoadSpec) -> Result<(Lease, Lease), DiarError> {
    let weights = governor
        .lease_weights(&spec.model, spec.weights_bytes, spec.residency)
        .map_err(|e| DiarError::Load(format!("the VRAM ledger refused the weights lease: {e}")))?;
    let workspace = governor
        .lease_workspace(&spec.model, spec.workspace_bytes)
        .map_err(|e| {
            DiarError::Load(format!("the VRAM ledger refused the workspace lease: {e}"))
        })?;
    Ok((weights, workspace))
}

#[cfg(any(feature = "cuda-rtx30", feature = "cuda"))]
fn runtime(spec: &LoadSpec) -> RuntimeConfig {
    use speakrs::inference::{CudaGraphs, CudaMath};
    let math = |m: Math| match m {
        Math::Fp32 => CudaMath::Fp32,
        Math::Tf32 => CudaMath::Tf32,
    };
    RuntimeConfig {
        cuda_segmentation_math: math(spec.segmentation_math),
        cuda_embedding_math: math(spec.embedding_math),
        cuda_graphs: if spec.graphs {
            CudaGraphs::Enabled
        } else {
            CudaGraphs::Disabled
        },
        ..RuntimeConfig::default()
    }
}

#[cfg(not(any(feature = "cuda-rtx30", feature = "cuda")))]
fn runtime(_spec: &LoadSpec) -> RuntimeConfig {
    RuntimeConfig::default()
}

/// Loads the models, leasing their VRAM first when a ledger is given (a CUDA mode), and runs
/// the smoke clip. The lease comes before anything is read from disk, so a card that cannot hold
/// the model says so before a file is touched. A refused lease or a missing file fails the load and the engine stays
/// not-ready with the reason.
///
/// # Errors
///
/// [`DiarError::Load`] with the reason: files missing, a lease refused, speakrs failing to
/// load, or the smoke run failing.
pub fn load(
    spec: &LoadSpec,
    governor: Option<&dyn Governor>,
    probe: Option<&dyn VramProbe>,
) -> Result<(SpeakrsBackend, LoadReport), DiarError> {
    let leases = match (spec.mode.is_cuda(), governor) {
        (true, Some(g)) => Some(lease_error(g, spec)?),
        _ => None,
    };
    let missing = missing_files(&spec.dir, spec.mode);
    if !missing.is_empty() {
        return Err(DiarError::Load(format!(
            "the model directory {} lacks {}; provision the speakrs model set into it",
            spec.dir.display(),
            missing.join(", ")
        )));
    }
    let free_before = probe.and_then(|p| p.mem_info().ok()).map(|(free, _)| free);

    let mode = spec.mode.speakrs();
    let bundle = ModelBundle::from_dir(&spec.dir)
        .map_err(|e| DiarError::Load(format!("model bundle: {e}")))?;
    let runtime = runtime(spec);
    let step = segmentation_step_seconds(mode);
    let seg = SegmentationModel::with_mode_and_config(
        bundle.segmentation_path(),
        step as f32,
        mode,
        &runtime,
    )
    .map_err(|e| DiarError::Load(format!("segmentation model: {e}")))?;
    let emb = EmbeddingModel::with_mode_and_config(bundle.embedding_path(), mode, &runtime)
        .map_err(|e| DiarError::Load(format!("embedding model: {e}")))?;
    let plda = PldaTransform::from_dir(bundle.plda_dir())
        .map_err(|e| DiarError::Load(format!("PLDA parameters: {e}")))?;

    let free_after = probe.and_then(|p| p.mem_info().ok()).map(|(free, _)| free);
    let leased = leases
        .as_ref()
        .map_or((0, 0), |(w, s)| (w.bytes(), s.bytes()));
    let lease_error_bytes = match (free_before, free_after, leases.is_some()) {
        (Some(before), Some(after), true) => {
            let taken = i64::try_from(before.saturating_sub(after)).unwrap_or(i64::MAX);
            let leased_total = i64::try_from(leased.0 + leased.1).unwrap_or(i64::MAX);
            Some(taken - leased_total)
        }
        _ => None,
    };
    let tune_file_active = spec.tune_file.as_deref().is_some_and(|f| {
        std::env::var_os("SPEAKRS_CUDA_TUNE_FILE").is_some_and(|v| Path::new(&v) == f)
    });

    let caps = DiarCapabilities {
        mode: spec.mode.as_str().to_owned(),
        segmentation_math: spec.segmentation_math.as_str().to_owned(),
        embedding_math: spec.embedding_math.as_str().to_owned(),
        model_revision: format!(
            "{}@{}",
            speakrs::models::MODEL_REPOSITORY,
            speakrs::models::MODEL_REVISION
        ),
        min_embed_samples: emb.min_num_samples(),
        step_samples: (step * 16_000.0) as usize,
        // speakrs' segmentation runs its primary batch of 32 windows (`PRIMARY_BATCH_SIZE`,
        // src/inference/segmentation.rs in 0.8.1); M1 checks the resulting estimate with nsys.
        batch_windows: 32,
        window_samples: seg.window_samples(),
    };
    let config = PipelineConfig::for_mode(mode);
    let mut backend = SpeakrsBackend {
        seg,
        emb,
        plda,
        config,
        caps,
        models_dir: spec.dir.clone(),
        _leases: leases.map(|(w, s)| vec![w, s]),
    };
    crate::backend::smoke(&mut backend)?;
    Ok((
        backend,
        LoadReport {
            lease_error_bytes,
            tune_file_active,
            leased_bytes: leased,
        },
    ))
}
