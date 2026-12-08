//! Word times of a native run: each window's alignment matrix through `ot_whisper`'s DTW into
//! the shared word module (`ot_engine_asr::whisper`), then back to the file's timeline, as
//! faster-whisper's batched pipeline does it with `word_timestamps=True`:
//!
//! 1. `find_alignment` per window: the tokenizer's word split of the text tokens plus
//!    `<|endoftext|>`, grouped by the DTW path's jump times;
//! 2. `add_word_timestamps` over the windows in decode order, one segment per window starting at
//!    the window's speech offset (`seek = int(offset × 100)`);
//! 3. `restore_speech_timestamps` through the speech chunks, here the windows' sample ranges;
//! 4. the oracle's own `words_from_segments`: each word stripped, empty ones dropped.
//!
//! `last_speech_timestamp` starts at 0 for each recording. faster-whisper keeps it on the
//! `BatchedInferencePipeline` object, so the oracle, which reuses one pipeline across the files
//! of a call, starts a later file from the previous file's last word; that only changes the
//! first-word-after-a-pause rule early in such a file.

use ot_engine_asr::whisper::{
    Alignment, SpeechTimestampsMap, Subsegment, WindowSegments, WordSpacing, add_word_timestamps,
    join_pauses, split_to_word_tokens, word_timings,
};
use ot_whisper::lane::AlignRequest;
use ot_whisper::manifest::WordTiming;
use ot_whisper::parity::HypothesisWord;

use super::dump::Window;
use crate::lane_run::Decoded;

/// Mel frames per second (`frames_per_second`).
const FRAMES_PER_SECOND: f64 = 100.0;

/// A window's words could not be assembled.
#[derive(Debug, thiserror::Error)]
pub(crate) enum WordsError {
    /// The prompt does not end with `<|notimestamps|>`, so it has no start sequence to align
    /// with.
    #[error("the prompt does not end with <|notimestamps|>")]
    Prompt,
    /// The tokenizer failed.
    #[error("tokenizer: {0}")]
    Tokenizer(String),
    /// A window's matrix is not a DTW input.
    #[error("window {0}: {1}")]
    Dtw(usize, ot_whisper::align::DtwError),
    /// A window was decoded without an alignment.
    #[error("window {0} has no alignment")]
    Missing(usize),
}

/// The alignment request of each window: faster-whisper's `sot_sequence` (the prompt without
/// its `<|notimestamps|>`) and `segment_size = ceil(duration) × 100` mel frames.
///
/// # Errors
///
/// [`WordsError::Prompt`] for a prompt that does not end with `no_timestamps`.
pub(crate) fn align_requests(
    prompt: &[u32],
    no_timestamps: u32,
    windows: &[Window],
) -> Result<Vec<AlignRequest>, WordsError> {
    let Some((&last, start)) = prompt.split_last() else {
        return Err(WordsError::Prompt);
    };
    if last != no_timestamps {
        return Err(WordsError::Prompt);
    }
    Ok(windows
        .iter()
        .map(|w| AlignRequest {
            start_sequence: start.to_vec(),
            num_frames: mel_frames(w.duration),
        })
        .collect())
}

#[expect(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    reason = "a window lasts at most 30 s; int(ceil(duration) * 100) as faster-whisper takes it"
)]
fn mel_frames(duration: f64) -> usize {
    (duration.ceil() * FRAMES_PER_SECOND) as usize
}

/// The language code of the prompt's language token (`<|en|>` gives `en`), for the word split;
/// `en` when the prompt has none (an English-only model).
#[must_use]
pub(crate) fn language(tokenizer: &tokenizers::Tokenizer, prompt: &[u32]) -> String {
    prompt
        .get(1)
        .and_then(|id| tokenizer.id_to_token(*id))
        .and_then(|t| {
            t.strip_prefix("<|")
                .and_then(|t| t.strip_suffix("|>"))
                .map(str::to_owned)
        })
        .filter(|code| code.len() <= 3 && code.chars().all(|c| c.is_ascii_lowercase()))
        .unwrap_or_else(|| "en".to_owned())
}

/// What the word assembly needs besides the windows.
pub(crate) struct WordContext<'a> {
    /// The model's tokenizer.
    pub tokenizer: &'a tokenizers::Tokenizer,
    /// `<|endoftext|>`.
    pub eot: u32,
    /// The language code of the word split.
    pub language: &'a str,
    /// How the model's words are timed (its manifest's).
    pub timing: &'a WordTiming,
}

/// Every word of a recording on the file's timeline, and the bytes its alignments moved off the
/// device.
///
/// # Errors
///
/// [`WordsError`] for a window without an alignment, a matrix DTW refuses, or a tokenizer failure.
#[expect(
    clippy::cast_possible_truncation,
    reason = "int(offset * 100) as faster-whisper takes the seek"
)]
pub(crate) fn file_words(
    cx: &WordContext<'_>,
    windows: &[Window],
    decoded: &[Decoded],
) -> Result<(Vec<HypothesisWord>, usize), WordsError> {
    let mut segments = Vec::with_capacity(windows.len());
    let mut alignments = Vec::with_capacity(windows.len());
    let mut d2h = 0;
    let spacing = WordSpacing::of_vocab(cx.tokenizer.get_vocab(false).keys());
    for (k, (window, d)) in windows.iter().zip(decoded).enumerate() {
        let matrix = d.alignment.as_ref().ok_or(WordsError::Missing(k))?;
        d2h += matrix.d2h_bytes();
        let text_tokens: Vec<u32> = d.tokens.iter().copied().filter(|t| *t < cx.eot).collect();
        let native = matrix
            .alignment_for(cx.timing, &text_tokens)
            .map_err(|e| WordsError::Dtw(k, e))?;
        let alignment = Alignment {
            pairs: native.pairs,
            text_token_probs: native.text_token_probs,
        };
        let mut text = text_tokens;
        let mut with_eot = text.clone();
        with_eot.push(cx.eot);
        let (words, word_tokens) =
            split_to_word_tokens(&with_eot, cx.eot, cx.language, spacing, |ids| {
                cx.tokenizer
                    .decode(ids, true)
                    .map_err(|e| WordsError::Tokenizer(e.to_string()))
            })?;
        let timings = word_timings(&words, &word_tokens, &alignment);
        alignments.push(match spacing {
            WordSpacing::Separate => join_pauses(timings, |w| &mut w.word),
            WordSpacing::Attached => timings,
        });
        segments.push(WindowSegments {
            seek: (window.offset * FRAMES_PER_SECOND) as i64,
            subsegments: vec![Subsegment {
                start: window.offset,
                end: window.offset + window.duration,
                tokens: std::mem::take(&mut text),
                words: Vec::new(),
            }],
        });
    }
    add_word_timestamps(&mut segments, alignments, cx.eot, 0.0);
    let chunks: Vec<[u64; 2]> = windows.iter().flat_map(|w| w.ranges.clone()).collect();
    let map = SpeechTimestampsMap::new(&chunks);
    let mut out = Vec::new();
    for sub in segments.iter_mut().flat_map(|s| &mut s.subsegments) {
        map.restore_words(&mut sub.words);
        for word in &sub.words {
            let w = word.word.trim();
            if !w.is_empty() && word.start.is_finite() && word.end.is_finite() {
                out.push(HypothesisWord {
                    w: w.to_owned(),
                    start: word.start,
                    end: word.end,
                    speaker: None,
                    p: Some(word.probability),
                });
            }
        }
    }
    Ok((out, d2h))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn window(offset: f64, duration: f64) -> Window {
        Window {
            offset,
            duration,
            ranges: vec![[0, 1]],
        }
    }

    #[test]
    fn requests_take_the_start_sequence_and_whole_seconds_of_frames() {
        let windows = [window(0.0, 29.3), window(29.3, 1.0), window(30.3, 0.01)];
        let got = align_requests(&[50258, 50259, 50360, 50364], 50364, &windows).unwrap();
        assert_eq!(got[0].start_sequence, [50258, 50259, 50360]);
        let frames: Vec<usize> = got.iter().map(|r| r.num_frames).collect();
        assert_eq!(frames, [3000, 100, 100]);
        assert!(matches!(
            align_requests(&[50258, 50259], 50364, &windows),
            Err(WordsError::Prompt)
        ));
    }
}
