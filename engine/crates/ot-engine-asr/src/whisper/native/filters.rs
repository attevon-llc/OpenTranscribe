//! The two per-window rules a request or a model can switch on, applied to a window's words
//! before the timeline maps them back to the file.
//!
//! - `hallucination_silence_threshold`: faster-whisper's rule (`ot_whisper::search::hallucination`)
//!   for silence before invented text. faster-whisper's batched pipeline, which v0.7.0 ran,
//!   discarded the option, so the setting never did anything there; here it does. The rule is
//!   defined over a sequential seek and the engine decodes each VAD window once, so the
//!   adaptation is: the window's one segment goes through the rule as a window of its own, and a
//!   segment the rule would cut away is dropped. The audio after the seek the rule would pick is
//!   not decoded a second time.
//! - The `crisperwhisper` word normaliser: CrisperWhisper writes disfluencies as bracket tokens
//!   (`[UM]`, `[UH]`); v0.7.0's `normalize_crisperwhisper` kept them and lower-cased them to
//!   `[um]`. Spacing and pauses are the tokenizer split's business (`whisper::split`). A batch
//!   window's timeline applies it as it builds the segments; a live AlignAtt update, which never
//!   reaches a timeline, gets it through `normalise_segments`, so live and batch read alike.

use ot_whisper::search::hallucination::{self, SeekContext, Word, WordSegment};

use crate::descriptors::WordNormaliser;
use crate::whisper::words::{FRAMES_PER_SECOND, Subsegment};

/// Where a window sits on the speech timeline.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct WindowFacts {
    /// The window's start, seconds.
    pub offset_s: f64,
    /// Seconds of speech in the window.
    pub duration_s: f64,
    /// The end of the last speech kept before this window, seconds.
    pub last_speech_s: f64,
    /// The duration of the audio, seconds.
    pub content_s: f64,
}

/// Seconds a Whisper window spans (`(seek + 3000) * 0.01`).
const WINDOW_S: f64 = 30.0;

/// Whether the rule drops the window's segment: its words look invented and sit between
/// silences longer than `threshold` seconds.
#[must_use]
pub(crate) fn drops_hallucination(sub: &Subsegment, at: &WindowFacts, threshold: f64) -> bool {
    let (Some(first), Some(last)) = (sub.words.first(), sub.words.last()) else {
        return false;
    };
    let segment = WordSegment {
        start: first.start,
        end: last.end,
        words: sub
            .words
            .iter()
            .map(|w| Word {
                word: w.word.clone(),
                start: w.start,
                end: w.end,
                probability: w.probability,
            })
            .collect(),
    };
    let window_seek = frames(at.offset_s);
    let ctx = SeekContext {
        window_seek,
        split_seek: window_seek + frames(at.duration_s),
        // The window is one segment without timestamp tokens: the seek after it is its end.
        single_timestamp_ending: true,
        time_offset: at.offset_s,
        segment_duration: at.duration_s,
        window_end_time: at.offset_s + WINDOW_S,
        last_speech_timestamp: at.last_speech_s,
        content_duration: at.content_s,
        content_frames: frames(at.content_s),
    };
    hallucination::apply(&[segment], &ctx, threshold).keep == 0
}

#[expect(
    clippy::cast_possible_truncation,
    reason = "seconds times 100 fit an i64 for any audio length"
)]
fn frames(seconds: f64) -> i64 {
    (seconds * FRAMES_PER_SECOND).round_ties_even() as i64
}

/// A word or text with the model's bracket tokens normalised as `normaliser` says.
#[must_use]
pub(crate) fn normalise_text(normaliser: WordNormaliser, text: &str) -> String {
    match normaliser {
        WordNormaliser::None => text.to_owned(),
        WordNormaliser::Crisperwhisper => lower_case_brackets(text),
    }
}

/// `segments` with their text and every word normalised as `normaliser` says.
pub(crate) fn normalise_segments(
    normaliser: WordNormaliser,
    segments: &mut [crate::types::Segment],
) {
    if normaliser == WordNormaliser::None {
        return;
    }
    for segment in segments {
        segment.text = normalise_text(normaliser, &segment.text);
        for word in &mut segment.words {
            word.text = normalise_text(normaliser, &word.text);
        }
    }
}

/// `[UM]` to `[um]`: every bracket that holds one run of non-space characters, as v0.7.0's
/// `_clean_word_surface` did for a word and the segment text rebuilt from them.
fn lower_case_brackets(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(open) = rest.find('[') {
        let (before, from_open) = rest.split_at(open);
        out.push_str(before);
        let inner = &from_open[1..];
        let token = inner
            .find(|c: char| c == ']' || c == '[' || c.is_whitespace())
            .filter(|&at| inner[at..].starts_with(']'))
            .map(|at| &from_open[..at + 2]);
        match token {
            Some(token) => {
                out.push_str(&token.to_lowercase());
                rest = &from_open[token.len()..];
            }
            None => {
                out.push('[');
                rest = &from_open[1..];
            }
        }
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
#[path = "filters_tests.rs"]
mod tests;
