//! Word timestamps from an alignment, as faster-whisper 1.2.1 assembles them: the one
//! word-assembly module of both Whisper runtimes (wave-2 plan section 2.4, `words.rs`).
//!
//! A port of the half of `WhisperModel.find_alignment` after CTranslate2's `align` (jump
//! points, word boundaries from the token split, frames at 50 per second), `merge_punctuations`
//! and `add_word_timestamps` (median and maximum duration clamp, sentence and segment boundary
//! rules) from `faster_whisper/transcribe.py:1567-1760, 1910-1952` at v1.2.1. The batched
//! pipeline v0.7.0 runs has one segment per window and no hallucination-silence rule, so
//! nothing past that is ported. It takes an [`Alignment`], CTranslate2's
//! `WhisperAlignmentResult` shape: the native runtime (`ot_whisper::align`) and the CTranslate2
//! bridge both produce it, and no runtime type appears here.
//!
//! Lifted from the S11 spike (`tools/engine-spikes/whisper-native/src/words.rs`), whose fixtures
//! `tests/fixtures/fw_words/` were written by its `py/make_fixtures.py` from faster-whisper's own
//! functions with `align` and the tokenizer replaced by planted values.
//!
//! Rounding follows numpy, which faster-whisper's values are: `round(np.float64, 2)` is
//! `rint(x * 100) / 100` (ties to even on the scaled value), not Python's decimal `round`.

use super::py_strip;

/// faster-whisper's default `prepend_punctuations`.
pub const PREPEND_PUNCTUATIONS: &str = "\"'“¿([{-";
/// faster-whisper's default `append_punctuations`.
pub const APPEND_PUNCTUATIONS: &str = "\"'.。,，!！?？:：”)]}、";
/// Marks after which a word may be clipped to twice the median duration.
const SENTENCE_END_MARKS: &str = ".。!！?？";
/// Mel frames per second; a segment's `seek` counts them.
pub const FRAMES_PER_SECOND: f64 = 100.0;
/// Encoder frames per second (`tokens_per_second`): one DTW frame is 20 ms.
pub const TOKENS_PER_SECOND: f64 = 50.0;

/// One window's alignment, CTranslate2's `WhisperAlignmentResult`: the DTW path as
/// `(row, frame)` pairs (row 0 is `<|notimestamps|>`, row `k` text token `k - 1`) and the
/// probability of each text token.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Alignment {
    /// The path.
    pub pairs: Vec<(u32, u32)>,
    /// One probability per text token.
    pub text_token_probs: Vec<f32>,
}

/// A word of [`word_timings`], before the segment rules.
#[derive(Debug, Clone, PartialEq)]
pub struct WordTiming {
    /// The word as decoded, with its leading space.
    pub word: String,
    /// Its tokens.
    pub tokens: Vec<u32>,
    /// Start, seconds from the window start.
    pub start: f64,
    /// End, seconds from the window start.
    pub end: f64,
    /// Mean probability of its tokens.
    pub probability: f64,
}

/// A finished word, seconds on the speech timeline (window offset included).
#[derive(Debug, Clone, PartialEq)]
pub struct TimedWord {
    /// The word.
    pub word: String,
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// Mean token probability.
    pub probability: f64,
}

/// One segment of a window (`_split_segments_by_timestamps` output); the batched pipeline
/// without timestamps makes exactly one per window.
#[derive(Debug, Clone, PartialEq)]
pub struct Subsegment {
    /// Start in seconds (`time_offset`).
    pub start: f64,
    /// End in seconds (`time_offset + duration`).
    pub end: f64,
    /// Its tokens, text and special.
    pub tokens: Vec<u32>,
    /// Filled by [`add_word_timestamps`].
    pub words: Vec<TimedWord>,
}

/// The segments of one window.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowSegments {
    /// `int(offset * 100)`: the window start in mel frames.
    pub seek: i64,
    /// Its segments.
    pub subsegments: Vec<Subsegment>,
}

/// `np.round(x, 2)`.
#[must_use]
pub fn np_round2(x: f64) -> f64 {
    (x * 100.0).round_ties_even() / 100.0
}

/// `find_alignment`'s jump times: the frame, in seconds, at which each row of the path starts.
#[must_use]
pub fn jump_times(alignment: &Alignment) -> Vec<f64> {
    let mut out = Vec::new();
    let mut previous = None;
    for &(row, frame) in &alignment.pairs {
        if previous != Some(row) {
            out.push(f64::from(frame) / TOKENS_PER_SECOND);
        }
        previous = Some(row);
    }
    out
}

/// The word grouping of `find_alignment`: `words` and `word_tokens` are the tokenizer's split of
/// the text tokens plus `<|endoftext|>` ([`super::split_to_word_tokens`]). A time the path does
/// not reach (a frameless window) is NaN, and so is the probability of a word without tokens.
#[must_use]
pub fn word_timings(
    words: &[String],
    word_tokens: &[Vec<u32>],
    alignment: &Alignment,
) -> Vec<WordTiming> {
    if word_tokens.len() <= 1 {
        return Vec::new();
    }
    let mut boundaries = vec![0usize];
    for t in &word_tokens[..word_tokens.len() - 1] {
        boundaries.push(boundaries[boundaries.len() - 1] + t.len());
    }
    let jumps = jump_times(alignment);
    let pick = |i: usize| jumps.get(i).copied().unwrap_or(f64::NAN);
    let probs = &alignment.text_token_probs;
    boundaries
        .windows(2)
        .zip(words.iter().zip(word_tokens))
        .map(|(b, (word, tokens))| {
            let p = &probs[b[0].min(probs.len())..b[1].min(probs.len())];
            #[expect(
                clippy::cast_precision_loss,
                reason = "a word has far fewer than 2^52 tokens"
            )]
            let probability = if p.is_empty() {
                f64::NAN
            } else {
                p.iter().map(|&v| f64::from(v)).sum::<f64>() / p.len() as f64
            };
            WordTiming {
                word: word.clone(),
                tokens: tokens.clone(),
                start: pick(b[0]),
                end: pick(b[1]),
                probability,
            }
        })
        .collect()
}

/// `merge_punctuations`: opening marks join the next word, closing marks the previous one.
pub fn merge_punctuations(alignment: &mut [WordTiming], prepended: &str, appended: &str) {
    if alignment.len() >= 2 {
        let mut j = alignment.len() - 1;
        for i in (0..alignment.len() - 1).rev() {
            let previous = &alignment[i];
            if previous.word.starts_with(' ') && prepended.contains(py_strip(&previous.word)) {
                let word = std::mem::take(&mut alignment[i].word);
                let tokens = std::mem::take(&mut alignment[i].tokens);
                let following = &mut alignment[j];
                following.word = word + &following.word;
                following.tokens = [tokens, std::mem::take(&mut following.tokens)].concat();
            } else {
                j = i;
            }
        }
    }
    let (mut i, mut j) = (0, 1);
    while j < alignment.len() {
        if !alignment[i].word.ends_with(' ') && appended.contains(alignment[j].word.as_str()) {
            let word = std::mem::take(&mut alignment[j].word);
            let tokens = std::mem::take(&mut alignment[j].tokens);
            alignment[i].word.push_str(&word);
            alignment[i].tokens.extend(tokens);
        } else {
            i = j;
        }
        j += 1;
    }
}

/// `np.median` of a non-empty slice.
fn median(v: &mut [f64]) -> f64 {
    v.sort_by(f64::total_cmp);
    let n = v.len();
    if n % 2 == 1 {
        v[n / 2]
    } else {
        (v[n / 2 - 1] + v[n / 2]) / 2.0
    }
}

/// The duration clamp and punctuation merge applied to each window's alignment; returns
/// `(median_duration, max_duration)`.
fn clamp_window(alignment: &mut [WordTiming]) -> (f64, f64) {
    let mut durations: Vec<f64> = alignment
        .iter()
        .map(|w| w.end - w.start)
        .filter(|&d| d != 0.0)
        .collect();
    let median_duration = if durations.is_empty() {
        0.0
    } else {
        median(&mut durations).min(0.7)
    };
    let max_duration = median_duration * 2.0;
    if !durations.is_empty() {
        for i in 1..alignment.len() {
            if alignment[i].end - alignment[i].start > max_duration {
                if SENTENCE_END_MARKS.contains(alignment[i].word.as_str()) {
                    alignment[i].end = alignment[i].start + max_duration;
                } else if SENTENCE_END_MARKS.contains(alignment[i - 1].word.as_str()) {
                    alignment[i].start = alignment[i].end - max_duration;
                }
            }
        }
    }
    merge_punctuations(alignment, PREPEND_PUNCTUATIONS, APPEND_PUNCTUATIONS);
    (median_duration, max_duration)
}

/// `add_word_timestamps` over windows in decode order: `alignments[k]` are the [`word_timings`]
/// of window `k`. Fills every subsegment's words and returns the new `last_speech_timestamp`.
/// The duration limits are per window, so batch boundaries do not change the result.
///
/// # Panics
///
/// When `alignments` and `segments` differ in length.
#[expect(
    clippy::cast_precision_loss,
    reason = "a seek in mel frames is far below 2^52"
)]
pub fn add_word_timestamps(
    segments: &mut [WindowSegments],
    mut alignments: Vec<Vec<WordTiming>>,
    eot: u32,
    mut last_speech_timestamp: f64,
) -> f64 {
    assert_eq!(segments.len(), alignments.len(), "one alignment per window");
    let limits: Vec<(f64, f64)> = alignments.iter_mut().map(|a| clamp_window(a)).collect();
    for ((segment, alignment), limit) in segments.iter_mut().zip(&alignments).zip(limits) {
        let mut word_index = 0;
        let time_offset = segment.seek as f64 / FRAMES_PER_SECOND;
        for sub in &mut segment.subsegments {
            let text_tokens = sub.tokens.iter().filter(|&&t| t < eot).count();
            let mut saved_tokens = 0;
            let mut words = Vec::new();
            while word_index < alignment.len() && saved_tokens < text_tokens {
                let timing = &alignment[word_index];
                if !timing.word.is_empty() {
                    words.push(TimedWord {
                        word: timing.word.clone(),
                        start: np_round2(time_offset + timing.start),
                        end: np_round2(time_offset + timing.end),
                        probability: timing.probability,
                    });
                }
                saved_tokens += timing.tokens.len();
                word_index += 1;
            }
            if let Some(end) = clip_segment_words(&mut words, sub, limit, last_speech_timestamp) {
                last_speech_timestamp = end;
            }
            sub.words = words;
        }
    }
    last_speech_timestamp
}

/// The segment-boundary rules of `add_word_timestamps`; returns the segment's new end when it
/// has words.
fn clip_segment_words(
    words: &mut [TimedWord],
    sub: &mut Subsegment,
    (median_duration, max_duration): (f64, f64),
    last_speech_timestamp: f64,
) -> Option<f64> {
    let n = words.len();
    if n == 0 {
        return None;
    }
    if words[0].end - last_speech_timestamp > median_duration * 4.0
        && (words[0].end - words[0].start > max_duration
            || (n > 1 && words[1].end - words[0].start > max_duration * 2.0))
    {
        if n > 1 && words[1].end - words[1].start > max_duration {
            let boundary = (words[1].end / 2.0).max(words[1].end - max_duration);
            words[0].end = boundary;
            words[1].start = boundary;
        }
        words[0].start = (words[0].end - max_duration).max(0.0);
    }
    if sub.start < words[0].end && sub.start - 0.5 > words[0].start {
        words[0].start = (words[0].end - median_duration).min(sub.start).max(0.0);
    } else {
        sub.start = words[0].start;
    }
    let last = n - 1;
    if sub.end > words[last].start && sub.end + 0.5 < words[last].end {
        words[last].end = (words[last].start + median_duration).max(sub.end);
    } else {
        sub.end = words[last].end;
    }
    Some(sub.end)
}
