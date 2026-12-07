//! `diart.blocks.utils.Binarize`: frame scores to speaker segments by a plain threshold.

use crate::frames::Scores;
use crate::window::SlidingWindow;

/// One continuous stretch of one speaker.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Piece {
    /// The global speaker (centre index).
    pub speaker: usize,
    /// Start, seconds: the middle of the first active frame.
    pub start: f64,
    /// End, seconds: the middle of the frame after the last active one.
    pub end: f64,
}

/// A speaker is active where its score is **above** `threshold` (not equal). Pieces come in the
/// order they end, then by speaker. A speaker still active on the last frame ends one frame past
/// the data.
#[must_use]
pub fn binarize(scores: &Scores, window: &SlidingWindow, threshold: f64) -> Vec<Piece> {
    let speakers = scores.speakers();
    let active = |t: usize, s: usize| scores.row(t).get(s).is_some_and(|&v| v > threshold);
    let mut starts = vec![window.middle(0); speakers];
    let mut pieces = Vec::new();
    for t in 0..scores.frames() {
        for (speaker, start) in starts.iter_mut().enumerate() {
            match (active(t, speaker), active(t + 1, speaker)) {
                (false, true) => *start = window.middle(t + 1),
                (true, false) => pieces.push(Piece {
                    speaker,
                    start: *start,
                    end: window.middle(t + 1),
                }),
                _ => {}
            }
        }
    }
    pieces
}
