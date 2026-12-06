//! Windows through the decode lane, shared by the `determinism` and `transcribe` legs.
//!
//! [`decode`] drives any `ot_whisper::lane::LaneDevice`: [`LaneRun`] builds the FP32 host
//! reference device ([`HOST_DEVICE`] in reports), `transcribe --device cuda` the CUDA lane
//! ([`CUDA_DEVICE`]).

use std::sync::Arc;
use std::time::Duration;

use ot_whisper::align::AlignMatrix;
use ot_whisper::input::WindowSource;
use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{
    AlignRequest, LaneConfig, LaneDevice, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate,
    WhisperLane,
};
use ot_whisper::manifest::{Dims, Manifest, ManifestError};
use ot_whisper::pipeline::{JobWindow, Transcriber, WindowQueue};
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};

/// The name reports give the host reference device.
pub(crate) const HOST_DEVICE: &str = "host-fp32";

/// The name reports give the CUDA lane device: FP16 storage, FP32 accumulation (WN-2).
pub(crate) const CUDA_DEVICE: &str = "cuda-fp16";

/// faster-whisper's batched pipeline search at beam `width` (1 is greedy): patience 1, length
/// penalty 1, no repetition rules, `max_initial_timestamp_index` 50, one hypothesis
/// (`ot_whisper::search::DecodeOptions::faster_whisper_batched`). `suppress` is the resolved list
/// (faster-whisper's `get_suppressed_tokens`); `suppress_begin` is applied only with
/// `suppress_blank`, from the manifest. `arithmetic` is CTranslate2's: FP32 as on the CPU (the
/// host reference), FP16 as the GPU baseline runs (the CUDA lane).
///
/// # Errors
///
/// The manifest's special token ids are not in Whisper's order.
pub(crate) fn batched_search(
    manifest: &Manifest,
    suppress: Vec<u32>,
    suppress_blank: bool,
    (width, max_new_tokens): (usize, Option<u32>),
    arithmetic: Arithmetic,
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
        arithmetic,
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

/// The lane geometry of a model with `groups` groups of `width` rows.
#[must_use]
pub(crate) fn lane_shape(dims: &Dims, groups: usize, width: usize) -> LaneShape {
    LaneShape {
        groups,
        width,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        replay_rows: 0,
        patience: 1.0,
    }
}

/// [`lane_shape`] with the capture buffers that align every group's windows: `heads` capture
/// heads, a replay row for each group's first row.
#[must_use]
pub(crate) fn aligning_shape(dims: &Dims, groups: usize, width: usize, heads: usize) -> LaneShape {
    let mut shape = lane_shape(dims, groups, width);
    shape.capture_heads = heads;
    shape.replay_rows = shape.replay_rows_needed();
    shape
}

/// One window's decode: its best tokens and, when it was aligned, its alignment matrix.
#[derive(Debug, Clone, Default, PartialEq)]
pub(crate) struct Decoded {
    /// The best hypothesis's tokens.
    pub tokens: Vec<u32>,
    /// The alignment matrix of those tokens.
    pub alignment: Option<AlignMatrix>,
}

/// Windows of one run: their inputs, the order they enter in, and the prompt and search they
/// share.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Windows<'a> {
    /// What every window is decoded from: host features or device PCM.
    pub inputs: &'a [WindowSource],
    /// Indices into `inputs`, in admission order.
    pub order: &'a [usize],
    /// Prompt token ids of every window.
    pub prompt: &'a [u32],
    /// The search.
    pub search: &'a WindowSearch,
    /// Each window's alignment request, by position in `inputs`; `None` aligns nothing.
    pub align: Option<&'a [AlignRequest]>,
}

/// Each window's best tokens and alignment, by position in `windows.inputs`, decoded on
/// `device`.
///
/// # Errors
///
/// The lane refused the shape or a window failed.
pub(crate) fn decode<D: LaneDevice>(
    device: D,
    windows: Windows<'_>,
    steps_per_check: usize,
) -> Result<Vec<Decoded>, LaneError> {
    let config = LaneConfig {
        steps_per_check,
        rules: LaneRules::of(&windows.search.rules),
    };
    let lane = WhisperLane::new(device, config)?;
    let queue = Arc::new(WindowQueue::new(windows.order.len().max(1)));
    for &i in windows.order {
        let window = JobWindow {
            job: u64::try_from(i).unwrap_or(u64::MAX),
            index: 0,
            last: true,
            window: LaneWindow {
                input: windows.inputs[i].clone(),
                prompt: windows.prompt.to_vec(),
                search: windows.search.clone(),
                align: windows.align.and_then(|a| a.get(i)).cloned(),
                tag: (),
            },
        };
        if queue.push_timeout(window, Duration::ZERO).is_err() {
            return Err(LaneError::Fit("the window queue is full".to_owned()));
        }
    }
    queue.close();
    let mut out = vec![Decoded::default(); windows.inputs.len()];
    let mut failed = None;
    Transcriber::new(lane, queue).run(&mut OpenGate, Duration::ZERO, |d| {
        let i = usize::try_from(d.job).unwrap_or(usize::MAX);
        match d.result {
            Ok(r) => {
                out[i] = Decoded {
                    tokens: r
                        .hypotheses
                        .into_iter()
                        .next()
                        .map(|h| h.tokens)
                        .unwrap_or_default(),
                    alignment: d.alignment,
                };
            }
            Err(e) => failed = Some(e),
        }
    })?;
    match failed {
        Some(e) => Err(e),
        None => Ok(out),
    }
}

/// One lane over the host model: its shape and the search every window shares.
pub(crate) struct LaneRun<'a> {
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
    /// Each window's best tokens on the host reference, by position in `features`; windows
    /// enter in `order`.
    ///
    /// # Errors
    ///
    /// The lane refused the shape or a window failed.
    pub(crate) fn decode(
        &self,
        features: &[Arc<[f32]>],
        order: &[usize],
    ) -> Result<Vec<Vec<u32>>, LaneError> {
        let shape = lane_shape(self.model.dims(), self.groups, self.width);
        let rules = LaneRules::of(&self.search.rules);
        let stepper = ModelStepper::new(self.model, shape.rows(), shape.positions)
            .with_memo(Arc::clone(self.memo));
        let inputs: Vec<WindowSource> = features.iter().map(|f| Arc::clone(f).into()).collect();
        let windows = Windows {
            inputs: &inputs,
            order,
            prompt: self.prompt,
            search: self.search,
            align: None,
        };
        let decoded = decode(
            HostLane::new(stepper, shape, rules),
            windows,
            self.steps_per_check,
        )?;
        Ok(decoded.into_iter().map(|d| d.tokens).collect())
    }
}
