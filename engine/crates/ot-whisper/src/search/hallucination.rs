//! `hallucination_silence_threshold`: skip the silence before a probable hallucination.
//!
//! A port of the word-timestamp block of faster-whisper 1.2.1's `generate_segments`
//! (`transcribe.py:1240-1343`; `get_end` in `utils.py:148-152`). Whisper tends to invent text in
//! long silences; the rule finds segments whose words look invented (improbable, very short or
//! very long) and that sit between silences, drops them, and moves the seek so the audio after
//! the silence is decoded again.
//!
//! It needs word timestamps and is defined over a seek: the window starting at `seek` is
//! decoded, and the rule says how much of its result to keep and where the next window starts.
//! faster-whisper's batched pipeline, which v0.7.0 runs, never applies it (it overwrites the
//! option with `None`, plan F12), so turning it on changes output against the baseline; how a
//! re-seek maps onto the engine's VAD windows (re-admitting a window from the new offset) is the
//! engine adapter's decision (LN-D). All arithmetic is `f64`, and Python's `round` (half to
//! even) is reproduced.

/// One word with its timing, as the word module produces it.
#[derive(Debug, Clone, PartialEq)]
pub struct Word {
    /// The word's text, with its leading space.
    pub word: String,
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// The word's probability.
    pub probability: f64,
}

/// A segment of the window with its words.
#[derive(Debug, Clone, PartialEq)]
pub struct WordSegment {
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// Words; empty when the segment has none.
    pub words: Vec<Word>,
}

/// The decoded window and its place in the audio.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SeekContext {
    /// The seek the window was decoded at, in mel frames (`previous_seek`).
    pub window_seek: i64,
    /// The seek after splitting the window at timestamps ([`super::Split::seek`]).
    pub split_seek: i64,
    /// Whether the window's tokens ended with a single timestamp.
    pub single_timestamp_ending: bool,
    /// Start of the window in seconds (`seek * 0.01`).
    pub time_offset: f64,
    /// The window's length in seconds.
    pub segment_duration: f64,
    /// `(window_seek + 3000) * 0.01`: where a full 30-second window would end.
    pub window_end_time: f64,
    /// End of the last speech already kept, in seconds.
    pub last_speech_timestamp: f64,
    /// Length of the audio in seconds.
    pub content_duration: f64,
    /// Length of the audio in mel frames.
    pub content_frames: i64,
}

/// What the rule decided for one window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Outcome {
    /// How many of the window's segments are kept (the first ones).
    pub keep: usize,
    /// Where the next window starts, in mel frames.
    pub seek: i64,
    /// The whole window was dropped to skip leading silence: nothing is kept and
    /// `last_speech_timestamp` is not advanced.
    pub skipped: bool,
}

/// Characters faster-whisper does not count as words. A word is skipped when it is a
/// SUBSTRING of this string (Python's `in`), which includes the empty word.
const PUNCTUATION: &str = "\"'“¿([{-\"'.。,，!！?？:：”)]}、";

const FRAMES_PER_SECOND: f64 = 100.0;

/// Python's `round(x)` to an integer: half to even.
fn py_round(x: f64) -> i64 {
    #[expect(
        clippy::cast_possible_truncation,
        reason = "seconds times 100 fit an i64 for any audio length"
    )]
    let rounded = x.round_ties_even() as i64;
    rounded
}

/// `word_anomaly_score`: improbable, very short or very long words score.
fn word_anomaly_score(word: &Word) -> f64 {
    let duration = word.end - word.start;
    let mut score = 0.0;
    if word.probability < 0.15 {
        score += 1.0;
    }
    if duration < 0.133 {
        score += (0.133 - duration) * 15.0;
    }
    if duration > 2.0 {
        score += duration - 2.0;
    }
    score
}

/// `is_segment_anomaly`: the first eight non-punctuation words score at least 3, or about one
/// per word. A segment without words is not an anomaly; one whose words are all punctuation is.
fn is_segment_anomaly(segment: Option<&WordSegment>) -> bool {
    let Some(segment) = segment.filter(|s| !s.words.is_empty()) else {
        return false;
    };
    let words: Vec<&Word> = segment
        .words
        .iter()
        .filter(|w| !PUNCTUATION.contains(w.word.as_str()))
        .take(8)
        .collect();
    let score: f64 = words.iter().map(|w| word_anomaly_score(w)).sum();
    #[expect(clippy::cast_precision_loss, reason = "at most eight words")]
    let count = words.len() as f64;
    score >= 3.0 || score + 0.01 >= count
}

fn next_words_segment(segments: &[WordSegment]) -> Option<&WordSegment> {
    segments.iter().find(|s| !s.words.is_empty())
}

/// `get_end`: the end of the last word, else of the last segment.
#[must_use]
pub fn last_end(segments: &[WordSegment]) -> Option<f64> {
    segments
        .iter()
        .rev()
        .find_map(|s| s.words.last().map(|w| w.end))
        .or_else(|| segments.last().map(|s| s.end))
}

/// Applies the rule to one decoded window.
///
/// Before the rule, the seek moves to the last word's end when the window did not end with a
/// single timestamp (`transcribe.py:1287-1291`), as it does whenever word timestamps are on.
#[must_use]
pub fn apply(segments: &[WordSegment], ctx: &SeekContext, threshold: f64) -> Outcome {
    let mut seek = ctx.split_seek;
    if !ctx.single_timestamp_ending
        && let Some(end) = last_end(segments).filter(|end| *end > ctx.time_offset)
    {
        seek = py_round(end * FRAMES_PER_SECOND);
    }
    if let Some(first) = next_words_segment(segments)
        && is_segment_anomaly(Some(first))
    {
        let gap = first.start - ctx.time_offset;
        if gap > threshold {
            return Outcome {
                keep: 0,
                seek: ctx.window_seek + py_round(gap * FRAMES_PER_SECOND),
                skipped: true,
            };
        }
    }
    let mut hal_last_end = ctx.last_speech_timestamp;
    for (index, segment) in segments.iter().enumerate() {
        if segment.words.is_empty() {
            continue;
        }
        if is_segment_anomaly(Some(segment)) {
            let next = next_words_segment(&segments[index + 1..]);
            let hal_next_start = next.map_or(ctx.time_offset + ctx.segment_duration, |n| {
                n.words.first().map_or(n.start, |w| w.start)
            });
            let silence_before = segment.start - hal_last_end > threshold
                || segment.start < threshold
                || segment.start - ctx.time_offset < 2.0;
            let silence_after = hal_next_start - segment.end > threshold
                || is_segment_anomaly(next)
                || ctx.window_end_time - segment.end < 2.0;
            if silence_before && silence_after {
                let mut new_seek =
                    py_round((ctx.time_offset + 1.0).max(segment.start) * FRAMES_PER_SECOND);
                if ctx.content_duration - segment.end < threshold {
                    new_seek = ctx.content_frames;
                }
                return Outcome {
                    keep: index,
                    seek: new_seek,
                    skipped: false,
                };
            }
        }
        hal_last_end = segment.end;
    }
    Outcome {
        keep: segments.len(),
        seek,
        skipped: false,
    }
}

#[cfg(test)]
#[path = "hallucination_tests.rs"]
mod tests;
