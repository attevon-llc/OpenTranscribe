//! `ot-whisper-bench determinism`: the determinism rows of WN plan section 3.2 for the decode
//! lane. Every window of an O-real-T oracle set is decoded through the pipeline at each group
//! count, in window order, and once more at the largest count in reverse order (a different
//! refill order); each run's tokens are compared with the first run's.
//!
//! This leg runs the lane on the FP32 host reference device and compares tokens;
//! [`crate::determinism_cuda`] runs the CUDA lane and compares tokens, scores and alignments bit
//! for bit. The report names the device it ran on.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_whisper::lane::host::EncodeMemo;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::Arithmetic;
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::ModelWeights;
use serde::{Deserialize, Serialize};

use crate::lane_run::{HOST_DEVICE, LaneRun, batched_search};

/// What the leg asks for.
#[derive(Debug, Clone)]
pub(crate) struct Args {
    /// Exported model directory (`manifest.json`, `weights.safetensors`).
    pub model: PathBuf,
    /// O-real-T output directory (`reference.json`, `reference.safetensors`).
    pub oracle: PathBuf,
    /// Group counts to run.
    pub groups: Vec<usize>,
    /// Beam widths to run (1 is greedy).
    pub beams: Vec<usize>,
    /// New-token limit per window (faster-whisper's `max_new_tokens`).
    pub max_new_tokens: Option<u32>,
    /// Decode only the first this many windows.
    pub limit: Option<usize>,
    /// Steps per check of the lane.
    pub steps_per_check: usize,
}

/// A failed determinism leg.
#[derive(Debug, thiserror::Error)]
pub(crate) enum DeterminismError {
    /// A file could not be read or parsed.
    #[error("{0}: {1}")]
    Input(PathBuf, String),
    /// No GPU runtime was opened.
    #[error(transparent)]
    Gpu(#[from] crate::gpu::GpuError),
    /// The model could not be put on the device or the lane not built.
    #[error(transparent)]
    Device(#[from] ot_whisper::cuda::DeviceError),
    /// The window dump is not usable.
    #[error(transparent)]
    Dump(#[from] crate::transcribe::dump::DumpError),
    /// The lane failed.
    #[error(transparent)]
    Lane(#[from] ot_whisper::lane::LaneError),
    /// The arguments make no run.
    #[error("{0}")]
    Usage(&'static str),
}

#[derive(Deserialize)]
struct Oracle {
    prompt: Vec<u32>,
    windows: Vec<OracleWindow>,
}

#[derive(Deserialize)]
struct OracleWindow {
    n: usize,
}

/// One run compared with the first run of its beam width.
#[derive(Debug, Serialize)]
pub(crate) struct Row {
    /// Beam width.
    pub beam: usize,
    /// Groups in the lane.
    pub groups: usize,
    /// `forward` (window order) or `reverse`.
    pub order: &'static str,
    /// Windows whose tokens equal the first run's.
    pub identical: usize,
    /// `identical / windows`.
    pub share: f64,
    /// Oracle indices `n` of the windows that differ.
    pub differing: Vec<usize>,
}

/// The `determinism.json` document.
#[derive(Debug, Serialize)]
pub(crate) struct Report {
    /// `ot-wn-determinism/v1`.
    pub schema: &'static str,
    /// The device the lane ran on.
    pub device: &'static str,
    /// The model directory.
    pub model: String,
    /// Windows decoded per run.
    pub windows: usize,
    /// One row per run.
    pub rows: Vec<Row>,
    /// Lowest share of windows identical to the first run's across the group counts (CUDA leg).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub g1_vs_g8_identity: Option<f64>,
    /// Lowest share across the refill orders (CUDA leg).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub refill_identity: Option<f64>,
    /// The share when every window is featurised on the host, as when the PCM arena is full
    /// (CUDA leg).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fallback_identity: Option<f64>,
}

fn input(path: &Path, e: impl std::fmt::Display) -> DeterminismError {
    DeterminismError::Input(path.to_path_buf(), e.to_string())
}

/// Runs the leg.
///
/// # Errors
///
/// [`DeterminismError`] for unreadable inputs, empty group or beam lists, and lane failures.
pub(crate) fn run(args: &Args) -> Result<Report, DeterminismError> {
    let (Some(&max_groups), false) = (args.groups.iter().max(), args.beams.is_empty()) else {
        return Err(DeterminismError::Usage(
            "--groups and --beam need at least one value",
        ));
    };
    let weights = ModelWeights::open(&args.model).map_err(|e| input(&args.model, e))?;
    let model = HostModel::new(&weights).map_err(|e| input(&args.model, e))?;
    let manifest = weights.manifest();
    let json = args.oracle.join("reference.json");
    let text = std::fs::read_to_string(&json).map_err(|e| input(&json, e))?;
    let oracle: Oracle = serde_json::from_str(&text).map_err(|e| input(&json, e))?;
    let st_path = args.oracle.join("reference.safetensors");
    let tensors = MappedSafetensors::open(&st_path).map_err(|e| input(&st_path, e))?;
    let take = args.limit.unwrap_or(usize::MAX);
    let (mut ns, mut windows) = (Vec::new(), Vec::new());
    for w in oracle.windows.iter().take(take) {
        let (_, features) = tensors
            .f32(&format!("features_fw.{}", w.n))
            .map_err(|e| input(&st_path, e))?;
        ns.push(w.n);
        windows.push(Arc::<[f32]>::from(features));
    }
    let memo = Arc::new(EncodeMemo::default());
    let mut rows = Vec::new();
    for &beam in &args.beams {
        let search = batched_search(
            manifest,
            manifest.suppress_tokens.clone(),
            true,
            (beam, args.max_new_tokens),
            Arithmetic::F32,
        )
        .map_err(|e| input(&args.model, e))?;
        let forward: Vec<usize> = (0..windows.len()).collect();
        let reverse: Vec<usize> = forward.iter().rev().copied().collect();
        let mut runs = args
            .groups
            .iter()
            .map(|g| (*g, "forward", &forward))
            .collect::<Vec<_>>();
        runs.push((max_groups, "reverse", &reverse));
        let mut first: Option<Vec<Vec<u32>>> = None;
        for (groups, order, sequence) in runs {
            let lane = LaneRun {
                model: &model,
                memo: &memo,
                search: &search,
                prompt: &oracle.prompt,
                groups,
                width: beam,
                steps_per_check: args.steps_per_check,
            };
            let tokens = lane.decode(&windows, sequence)?;
            let base = first.get_or_insert_with(|| tokens.clone());
            let differing: Vec<usize> = (0..tokens.len())
                .filter(|i| tokens[*i] != base[*i])
                .map(|i| ns[i])
                .collect();
            let identical = tokens.len() - differing.len();
            rows.push(Row {
                beam,
                groups,
                order,
                identical,
                share: identical as f64 / tokens.len().max(1) as f64,
                differing,
            });
        }
    }
    Ok(Report {
        schema: "ot-wn-determinism/v1",
        device: HOST_DEVICE,
        model: args.model.display().to_string(),
        windows: windows.len(),
        rows,
        g1_vs_g8_identity: None,
        refill_identity: None,
        fallback_identity: None,
    })
}
