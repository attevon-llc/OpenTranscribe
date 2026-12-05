//! Windows through the decode lane, shared by the `determinism` and `transcribe` legs.
//!
//! The lane runs on the FP32 host reference device until the CUDA lane device lands (it plugs in
//! behind `ot_whisper::lane::LaneDevice`); [`HOST_DEVICE`] names it in every report.

use std::sync::Arc;
use std::time::Duration;

use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{
    LaneConfig, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::manifest::{Manifest, ManifestError};
use ot_whisper::pipeline::{JobWindow, Transcriber, WindowQueue};
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};

/// The name reports give the host reference device.
pub const HOST_DEVICE: &str = "host-fp32";

/// faster-whisper's batched pipeline search at beam `width` (1 is greedy): patience 1, length
/// penalty 1, no repetition rules, `max_initial_timestamp_index` 50, one hypothesis
/// (`ot_whisper::search::DecodeOptions::faster_whisper_batched`). `suppress` is the resolved list
/// (faster-whisper's `get_suppressed_tokens`); `suppress_begin` is applied only with
/// `suppress_blank`, from the manifest.
///
/// # Errors
///
/// The manifest's special token ids are not in Whisper's order.
pub fn batched_search(
    manifest: &Manifest,
    suppress: Vec<u32>,
    suppress_blank: bool,
    width: usize,
    max_new_tokens: Option<u32>,
) -> Result<WindowSearch, ManifestError> {
    let rules = LogitRules {
        special: manifest.special_tokens()?,
        suppress,
        suppress_begin: if suppress_blank {
            manifest.begin_suppress_tokens.clone()
        } else {
            Vec::new()
        },
        repetition_penalty: 1.0,
        no_repeat_ngram_size: 0,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    };
    Ok(WindowSearch {
        rules,
        strategy: Strategy::Beam {
            width,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens,
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
    })
}

/// One lane over the host model: its shape and the search every window shares.
pub struct LaneRun<'a> {
    /// The model.
    pub model: &'a HostModel,
    /// Encoder outputs shared between runs over the same windows.
    pub memo: &'a Arc<EncodeMemo>,
    /// The search.
    pub search: &'a WindowSearch,
    /// Prompt token ids of every window.
    pub prompt: &'a [u32],
    /// Groups of the lane.
    pub groups: usize,
    /// Rows per group (the beam width).
    pub width: usize,
    /// Decode steps per check.
    pub steps_per_check: usize,
}

impl LaneRun<'_> {
    /// Each window's best tokens, by position in `features`; windows enter in `order`.
    ///
    /// # Errors
    ///
    /// The lane refused the shape or a window failed.
    pub fn decode(
        &self,
        features: &[Arc<[f32]>],
        order: &[usize],
    ) -> Result<Vec<Vec<u32>>, LaneError> {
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
        let queue = Arc::new(WindowQueue::new(order.len().max(1)));
        for &i in order {
            let window = JobWindow {
                job: u64::try_from(i).unwrap_or(u64::MAX),
                index: 0,
                last: true,
                window: LaneWindow {
                    features: Arc::clone(&features[i]),
                    prompt: self.prompt.to_vec(),
                    search: self.search.clone(),
                    tag: (),
                },
            };
            if queue.push_timeout(window, Duration::ZERO).is_err() {
                return Err(LaneError::Fit("the window queue is full".to_owned()));
            }
        }
        queue.close();
        let mut out = vec![Vec::new(); features.len()];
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
                        .unwrap_or_default();
                }
                Err(e) => failed = Some(e),
            }
        })?;
        match failed {
            Some(e) => Err(e),
            None => Ok(out),
        }
    }
}
