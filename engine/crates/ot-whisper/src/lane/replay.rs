//! What a decoded window's alignment replay takes (plan section 5.9): the teacher-forced
//! sequence CTranslate2's `align` feeds, the item `walign_post` processes, and whether a window's
//! request fits the lane.

use super::LaneError;
use super::admit::{AlignRequest, LaneRules};
use super::state::LaneShape;
use crate::align::AlignMatrix;
use crate::reference::align::AlignItem;
use crate::reference::search::WindowResult;

/// What a decoded window's alignment takes.
pub(super) enum Replay {
    /// A replay of `sequence`, post-processed as `item`.
    Run { sequence: Vec<u32>, item: AlignItem },
    /// Nothing to replay: no text, no encoder frames (fewer than two mel frames, CTranslate2
    /// 4.8.1 and later), or no position left for the sequence. The matrix is empty.
    Empty(AlignMatrix),
}

/// The replay of `result`'s best hypothesis: `start_sequence`, `<|notimestamps|>`, its text
/// tokens (ids below `<|endoftext|>`) and `<|endoftext|>`, CTranslate2's `align` input
/// (`src/models/whisper.cc:449-461` at v4.8.4). `None` without a hypothesis.
pub(super) fn replay_of(
    result: &WindowResult,
    request: &AlignRequest,
    rules: &LaneRules,
    shape: &LaneShape,
) -> Option<Replay> {
    let special = rules.special;
    let text: Vec<u32> = result
        .hypotheses
        .first()?
        .tokens
        .iter()
        .copied()
        .filter(|t| *t < special.eot)
        .collect();
    let frames = (request.num_frames / 2).min(shape.frames);
    // A hypothesis that filled every position has no room for `<|endoftext|>`: it is not
    // aligned, as CTranslate2 cannot embed a position past the model's.
    let fits = request.start_sequence.len() + text.len() + 2 <= shape.positions;
    if text.is_empty() || frames == 0 || !fits {
        return Some(Replay::Empty(AlignMatrix {
            rows: text.len() + 1,
            frames: 0,
            values: Vec::new(),
            text_token_probs: Vec::new(),
        }));
    }
    let mut sequence = request.start_sequence.clone();
    sequence.push(special.no_timestamps);
    sequence.extend(&text);
    sequence.push(special.eot);
    let item = AlignItem {
        tokens: sequence.len(),
        first: request.start_sequence.len(),
        frames,
    };
    Some(Replay::Run { sequence, item })
}

/// Why a window's alignment request does not fit the lane, if it does not.
pub(super) fn check_align(request: &AlignRequest, shape: &LaneShape) -> Option<LaneError> {
    if !shape.aligns() {
        return Some(LaneError::Fit(
            "the window asks for alignment and the lane captures no alignment heads".into(),
        ));
    }
    // The longest replay: start sequence, `<|notimestamps|>`, every position the decode may
    // fill, `<|endoftext|>`; the decode's own fit check bounds the text by the positions.
    if request.start_sequence.len() + 2 > shape.positions {
        return Some(LaneError::Fit(format!(
            "a start sequence of {} tokens for rows of {}",
            request.start_sequence.len(),
            shape.positions
        )));
    }
    None
}
