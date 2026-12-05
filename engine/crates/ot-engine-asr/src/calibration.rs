//! The per-model timing offset, applied in exactly one place: a backend's result path, right
//! before [`validate_words`] (Wave 2 plan section 4.3).
//!
//! The offset is the descriptor's `timing_offset_ms` (0 for Whisper, which must equal the
//! uncalibrated baseline; the S2 constant for Parakeet). [`finish_segments`] is the only way to
//! build [`CheckedSegments`], so a window result cannot skip the shift or take it twice.

use crate::error::WordError;
use crate::types::{CheckedSegments, Segment};
use crate::validate::validate_words;

/// The shortest word a shift may leave, seconds: a word pushed against 0 keeps this length so
/// `start < end` still holds.
pub const MIN_WORD_S: f64 = 0.001;

/// Shifts every word and segment bound by `offset_ms`, clamps at 0, and keeps each word's
/// `start < end` (a word squeezed against 0 keeps [`MIN_WORD_S`]).
pub fn apply_offset(segments: &mut [Segment], offset_ms: i32) {
    if offset_ms == 0 {
        return;
    }
    let shift = f64::from(offset_ms) / 1000.0;
    for seg in segments {
        seg.start_s = (seg.start_s + shift).max(0.0);
        seg.end_s = (seg.end_s + shift).max(seg.start_s);
        for w in &mut seg.words {
            w.start_s = (w.start_s + shift).max(0.0);
            w.end_s = (w.end_s + shift).max(w.start_s + MIN_WORD_S);
        }
    }
}

/// The end of a backend's result path: [`apply_offset`] once, then [`validate_words`] against
/// `audio_len_s`.
///
/// # Errors
///
/// The first broken word rule.
pub fn finish_segments(
    mut segments: Vec<Segment>,
    offset_ms: i32,
    audio_len_s: f64,
) -> Result<CheckedSegments, WordError> {
    apply_offset(&mut segments, offset_ms);
    validate_words(&segments, audio_len_s)?;
    Ok(CheckedSegments(segments))
}
