//! The stepwise alignment replay, kept as the host reference of the one-pass alignment.
//!
//! CTranslate2's `align` (`src/models/whisper.cc:386-560` at v4.8.4) runs the decoder once over
//! the whole teacher-forced sequence. The lane used to replay it one token per decode step
//! instead; it now runs the sequence as one pass of rows, row `p` feeding position `p` and
//! attending to positions `0..=p` ([`crate::lane::LaneDevice::align`]). [`stepwise`] is the old
//! replay on a [`RowStepper`]: one step per position, each step one row. Every row of a pass
//! computes what that row's step computed, so the two give the same bits, and the tests hold
//! the pass to that.
//!
//! `assemble` turns the per-position outputs of either into the window's [`AlignMatrix`]: the
//! alignment heads' attention, post-processed ([`super::align::post`]), and each text token's
//! probability ([`super::align::token_prob`]).

use super::align::{AlignItem, AlignPost, post, token_prob};
use super::search::Arithmetic;
use crate::align::AlignMatrix;
use crate::lane::LaneError;
use crate::lane::host::{RowOut, RowStep, RowStepper};

/// How a replay's outputs become a matrix: the heads captured and the model's post-processing.
#[derive(Debug, Clone, Copy)]
pub struct AlignHeads<'a> {
    /// `(layer, head)` of each alignment head, in capture order.
    pub heads: &'a [[usize; 2]],
    /// Encoder frames of a captured line (every frame of the model).
    pub frames: usize,
    /// The model's post-processing.
    pub post: AlignPost,
    /// `<|endoftext|>`: token probabilities are over the ids below it.
    pub eot: u32,
    /// Which CTranslate2 arithmetic to reproduce.
    pub arithmetic: Arithmetic,
}

/// Position `p` of `sequence` as a row of stepper row `row`, its earlier positions held by the
/// same row: `hist` is `row` at every position (`hist.len() >= p + 1`).
#[must_use]
pub(crate) fn row_step<'a, W>(
    window: &'a W,
    row: usize,
    sequence: &[u32],
    hist: &'a [i32],
    p: usize,
) -> RowStep<'a, W> {
    RowStep {
        window,
        row,
        token: sequence[p],
        hist: &hist[..=p],
        capture: true,
    }
}

/// The history of a replay on stepper row `row`: `row` at each of `positions` positions.
///
/// # Errors
///
/// [`LaneError::Device`] for a row past `i32::MAX`.
pub(crate) fn replay_hist(row: usize, positions: usize) -> Result<Vec<i32>, LaneError> {
    let row = i32::try_from(row).map_err(|_| LaneError::Device(format!("row {row}")))?;
    Ok(vec![row; positions])
}

/// The replay of `sequence` on row `row` of `stepper`, one step per position as the lane ran
/// it before the one-pass alignment, assembled as `item`.
///
/// # Errors
///
/// The stepper's errors, and `assemble`'s.
pub fn stepwise<S: RowStepper>(
    stepper: &mut S,
    (window, row): (&S::Window, usize),
    sequence: &[u32],
    item: AlignItem,
    heads: &AlignHeads<'_>,
) -> Result<AlignMatrix, LaneError> {
    let hist = replay_hist(row, sequence.len())?;
    let mut outs = Vec::with_capacity(sequence.len());
    for p in 0..sequence.len() {
        outs.extend(stepper.step_rows(&[row_step(window, row, sequence, &hist, p)])?);
    }
    assemble(&outs, sequence, item, heads)
}

/// The matrix and text-token probabilities of `item` from `outs`, the output of each position
/// of `sequence` in order.
///
/// # Errors
///
/// [`LaneError::Device`] for outputs that do not cover the sequence or lack a captured head, or
/// an item [`post`] refuses.
pub(crate) fn assemble(
    outs: &[RowOut],
    sequence: &[u32],
    item: AlignItem,
    heads: &AlignHeads<'_>,
) -> Result<AlignMatrix, LaneError> {
    let (k, frames) = (heads.heads.len(), heads.frames);
    if outs.len() != sequence.len() || item.tokens != sequence.len() {
        return Err(LaneError::Device(format!(
            "{} outputs for a sequence of {} and an item of {} tokens",
            outs.len(),
            sequence.len(),
            item.tokens
        )));
    }
    let mut probs = vec![0.0f32; outs.len() * k * frames];
    for (p, out) in outs.iter().enumerate() {
        let cross = out
            .cross
            .as_ref()
            .ok_or_else(|| LaneError::Device(format!("position {p} captured nothing")))?;
        for (slot, [layer, head]) in heads.heads.iter().enumerate() {
            let src = cross
                .get(*layer)
                .and_then(|layer| layer.get(head * frames..(head + 1) * frames))
                .ok_or_else(|| LaneError::Device(format!("no head {head} of layer {layer}")))?;
            let at = (p * k + slot) * frames;
            probs[at..at + frames].copy_from_slice(src);
        }
    }
    let values = post(&probs, (k, frames), item, heads.post, heads.arithmetic)
        .map_err(|e| LaneError::Device(e.to_string()))?;
    let text = item.rows().saturating_sub(1);
    let text_token_probs = (item.first..item.first + text)
        .map(|p| {
            token_prob(
                &outs[p].logits,
                sequence[p + 1],
                heads.eot,
                heads.arithmetic,
            )
        })
        .collect();
    Ok(AlignMatrix {
        rows: item.rows(),
        frames: item.frames,
        values,
        text_token_probs,
    })
}
