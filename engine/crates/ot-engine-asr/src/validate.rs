//! The word rules every backend's output passes before it leaves the crate.

use crate::error::WordError;
use crate::types::Segment;

/// How far past the end of the audio a word may end, seconds: a model's last timestamp can
/// round past the final sample.
pub const END_SLACK_S: f64 = 0.5;

/// Checks the words of `segments` ([MP §3.7]: words are mandatory for every engine):
///
/// - a segment whose text is not blank has at least one word;
/// - every word has finite times and `0 <= start < end <= audio_len_s + 0.5`;
/// - inside a segment, no word starts before the word before it;
/// - every probability is in [0, 1].
///
/// # Errors
///
/// The first broken rule, naming the segment and word.
pub fn validate_words(segments: &[Segment], audio_len_s: f64) -> Result<(), WordError> {
    let limit_s = audio_len_s + END_SLACK_S;
    for (si, seg) in segments.iter().enumerate() {
        if seg.words.is_empty() && !seg.text.trim().is_empty() {
            return Err(WordError::MissingWords { segment: si });
        }
        let mut prev_start = f64::NEG_INFINITY;
        for (wi, w) in seg.words.iter().enumerate() {
            if !(w.start_s.is_finite() && w.end_s.is_finite() && w.probability.is_finite()) {
                return Err(WordError::NotFinite {
                    segment: si,
                    word: wi,
                });
            }
            if !(w.start_s >= 0.0 && w.start_s < w.end_s && w.end_s <= limit_s) {
                return Err(WordError::OutOfRange {
                    segment: si,
                    word: wi,
                    start_s: w.start_s,
                    end_s: w.end_s,
                    limit_s,
                });
            }
            if w.start_s < prev_start {
                return Err(WordError::Unordered {
                    segment: si,
                    word: wi,
                });
            }
            if !(0.0..=1.0).contains(&w.probability) {
                return Err(WordError::Probability {
                    segment: si,
                    word: wi,
                    probability: w.probability,
                });
            }
            prev_start = w.start_s;
        }
    }
    Ok(())
}
