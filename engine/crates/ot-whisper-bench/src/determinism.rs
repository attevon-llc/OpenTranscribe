//! `ot-whisper-bench determinism`: the determinism rows of WN plan section 3.2 for the decode
//! lane. Every window of an O-real-T oracle set is decoded through the pipeline at each group
//! count, in window order, and once more at the largest count in reverse order (a different
//! refill order); each run's tokens are compared with the first run's.
//!
//! The lane runs on the FP32 host reference device until the CUDA lane device lands (it plugs in
//! behind `ot_whisper::lane::LaneDevice`); the report names the device it ran on.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::pipeline::{JobWindow, Transcriber, WindowQueue};
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};
use ot_whisper::st::MappedSafetensors;
use ot_whisper::weights::ModelWeights;
use serde::{Deserialize, Serialize};

/// What the leg asks for.
#[derive(Debug, Clone)]
pub struct Args {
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
pub enum DeterminismError {
    /// A file could not be read or parsed.
    #[error("{0}: {1}")]
    Input(PathBuf, String),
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
pub struct Row {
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
pub struct Report {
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
}

fn input(path: &Path, e: impl std::fmt::Display) -> DeterminismError {
    DeterminismError::Input(path.to_path_buf(), e.to_string())
}

/// Runs the leg.
///
/// # Errors
///
/// [`DeterminismError`] for unreadable inputs, empty group or beam lists, and lane failures.
pub fn run(args: &Args) -> Result<Report, DeterminismError> {
    let (Some(&max_groups), false) = (args.groups.iter().max(), args.beams.is_empty()) else {
        return Err(DeterminismError::Usage(
            "--groups and --beam need at least one value",
        ));
    };
    let weights = ModelWeights::open(&args.model).map_err(|e| input(&args.model, e))?;
    let model = HostModel::new(&weights).map_err(|e| input(&args.model, e))?;
    let manifest = weights.manifest();
    let rules = LogitRules {
        special: manifest
            .special_tokens()
            .map_err(|e| input(&args.model, e))?,
        suppress: manifest.suppress_tokens.clone(),
        suppress_begin: manifest.begin_suppress_tokens.clone(),
        repetition_penalty: 1.0,
        no_repeat_ngram_size: 0,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    };
    let json = args.oracle.join("reference.json");
    let text = std::fs::read_to_string(&json).map_err(|e| input(&json, e))?;
    let oracle: Oracle = serde_json::from_str(&text).map_err(|e| input(&json, e))?;
    let st_path = args.oracle.join("reference.safetensors");
    let tensors = MappedSafetensors::open(&st_path).map_err(|e| input(&st_path, e))?;
    let take = args.limit.unwrap_or(usize::MAX);
    let mut windows = Vec::new();
    for w in oracle.windows.iter().take(take) {
        let (_, features) = tensors
            .f32(&format!("features_fw.{}", w.n))
            .map_err(|e| input(&st_path, e))?;
        windows.push((w.n, Arc::<[f32]>::from(features)));
    }
    let memo = Arc::new(EncodeMemo::default());
    let mut rows = Vec::new();
    for &beam in &args.beams {
        let search = WindowSearch {
            rules: rules.clone(),
            strategy: Strategy::Beam {
                width: beam,
                patience: 1.0,
            },
            length_penalty: 1.0,
            max_new_tokens: args.max_new_tokens,
            max_initial_timestamp_index: 50,
            num_hypotheses: 1,
        };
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
                .map(|i| windows[i].0)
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
        device: "host-fp32",
        model: args.model.display().to_string(),
        windows: windows.len(),
        rows,
    })
}

struct LaneRun<'a> {
    model: &'a HostModel,
    memo: &'a Arc<EncodeMemo>,
    search: &'a WindowSearch,
    prompt: &'a [u32],
    groups: usize,
    width: usize,
    steps_per_check: usize,
}

impl LaneRun<'_> {
    /// Each window's best tokens, by position in `windows`; windows enter in `order`.
    fn decode(
        &self,
        windows: &[(usize, Arc<[f32]>)],
        order: &[usize],
    ) -> Result<Vec<Vec<u32>>, DeterminismError> {
        let dims = self.model.dims();
        let shape = LaneShape {
            groups: self.groups,
            width: self.width,
            positions: dims.max_target_positions,
            layers: dims.decoder_layers,
            d_model: dims.d_model,
            capture_heads: 0,
            frames: dims.max_source_positions,
            replay_rows: 0,
            patience: 1.0,
        };
        let rules = LaneRules::of(&self.search.rules);
        let stepper = ModelStepper::new(self.model, shape.rows(), shape.positions)
            .with_memo(Arc::clone(self.memo));
        let config = LaneConfig {
            steps_per_check: self.steps_per_check,
            rules: rules.clone(),
        };
        let lane = WhisperLane::new(HostLane::new(stepper, shape, rules), config)?;
        let queue = Arc::new(WindowQueue::new(order.len()));
        for &i in order {
            let window = JobWindow {
                job: u64::try_from(i).unwrap_or(u64::MAX),
                index: 0,
                last: true,
                window: LaneWindow {
                    features: Arc::clone(&windows[i].1),
                    prompt: self.prompt.to_vec(),
                    search: self.search.clone(),
                    tag: (),
                },
            };
            if queue.push_timeout(window, Duration::ZERO).is_err() {
                return Err(DeterminismError::Usage("the window queue is full"));
            }
        }
        queue.close();
        let mut out = vec![Vec::new(); windows.len()];
        let mut failed = None;
        Transcriber::new(lane, queue).run(&mut OpenGate, Duration::ZERO, |d| {
            let i = usize::try_from(d.job).unwrap_or(usize::MAX);
            match d.result {
                Ok(r) => {
                    out[i] = r
                        .hypotheses
                        .into_iter()
                        .next()
                        .map(|h| h.tokens)
                        .unwrap_or_default()
                }
                Err(e) => failed = Some(e),
            }
        })?;
        match failed {
            Some(e) => Err(e.into()),
            None => Ok(out),
        }
    }
}
