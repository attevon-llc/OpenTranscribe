//! One decoded window to its segments on the file's timeline, as faster-whisper 1.2.1's batched
//! pipeline does it with `word_timestamps=True` and v0.7.0 then cleans it:
//!
//! 1. the alignment matrix through the DTW (`ot_whisper::align`) into `find_alignment`'s word
//!    timings ([`crate::whisper::word_timings`]), over the tokenizer's word split;
//! 2. `add_word_timestamps` for the window's one segment (`without_timestamps=True` makes one
//!    per window) with the file's `last_speech_timestamp`, carried from window to window in
//!    decode order;
//! 3. `restore_speech_timestamps` through every speech chunk of the file;
//! 4. v0.7.0's `_collect_segments` ([`crate::whisper::post`]).
//!
//! Windows must be handed over in index order, which is why the executor puts results back in
//! order per job before calling [`FileTimeline::window`].

use ot_whisper::align::AlignMatrix;

use super::text::WhisperText;
use crate::error::AsrError;
use crate::types::{Segment, Word};
use crate::whisper::post::collect_segments;
use crate::whisper::words::FRAMES_PER_SECOND;
use crate::whisper::{
    Alignment, SpeechTimestampsMap, Subsegment, WindowSegments, add_word_timestamps,
    split_to_word_tokens, word_timings,
};

/// The file-level state of the word timing of one job.
#[derive(Debug)]
pub struct FileTimeline {
    map: SpeechTimestampsMap,
    last_speech: f64,
    audio_len_s: f64,
}

/// What one decoded window brings.
#[derive(Debug)]
pub struct DecodedWindow<'a> {
    /// The best hypothesis's tokens (no end token).
    pub tokens: &'a [u32],
    /// Its alignment matrix.
    pub alignment: &'a AlignMatrix,
    /// The window's start on the speech timeline, seconds.
    pub offset_s: f64,
    /// Seconds of speech in the window.
    pub duration_s: f64,
    /// Mean log probability of its tokens, faster-whisper's `avg_logprob`.
    pub avg_logprob: f32,
    /// Probability of `<|nospeech|>`.
    pub no_speech_prob: f32,
}

/// `round(x, 3)`, as `_batched_segments_generator` rounds segment bounds.
fn round3(x: f64) -> f64 {
    (x * 1000.0).round_ties_even() / 1000.0
}

impl FileTimeline {
    /// The timeline of a file of `audio_len_s` seconds whose speech chunks are `chunks`
    /// (`[start, end)` samples, in order).
    #[must_use]
    pub fn new(chunks: &[[u64; 2]], audio_len_s: f64) -> Self {
        Self {
            map: SpeechTimestampsMap::new(chunks),
            last_speech: 0.0,
            audio_len_s,
        }
    }

    /// The segments of the next window in decode order, before calibration.
    ///
    /// # Errors
    ///
    /// [`AsrError::Backend`] when the matrix is not a DTW input or the tokenizer fails.
    #[expect(
        clippy::cast_possible_truncation,
        reason = "int(offset * 100) as faster-whisper takes the seek; probabilities are f32"
    )]
    pub fn window(
        &mut self,
        text: &WhisperText,
        language: &str,
        w: &DecodedWindow<'_>,
    ) -> Result<Vec<Segment>, AsrError> {
        let eot = text.manifest().tokens.eot;
        let native = w
            .alignment
            .alignment()
            .map_err(|e| AsrError::Backend(format!("alignment: {e}")))?;
        let alignment = Alignment {
            pairs: native.pairs,
            text_token_probs: native.text_token_probs,
        };
        let text_tokens: Vec<u32> = w.tokens.iter().copied().filter(|t| *t < eot).collect();
        let mut with_eot = text_tokens.clone();
        with_eot.push(eot);
        let (words, word_tokens) =
            split_to_word_tokens(&with_eot, eot, language, |ids| text.decode(ids))?;
        let timings = word_timings(&words, &word_tokens, &alignment);
        let mut segments = [WindowSegments {
            seek: (w.offset_s * FRAMES_PER_SECOND) as i64,
            subsegments: vec![Subsegment {
                start: w.offset_s,
                end: w.offset_s + w.duration_s,
                tokens: text_tokens.clone(),
                words: Vec::new(),
            }],
        }];
        self.last_speech = add_word_timestamps(&mut segments, vec![timings], eot, self.last_speech);
        let [window] = segments;
        let mut out = Vec::with_capacity(window.subsegments.len());
        for mut sub in window.subsegments {
            let (start, end) = (round3(sub.start), round3(sub.end));
            self.map.restore_words(&mut sub.words);
            let (start_s, end_s) = match (sub.words.first(), sub.words.last()) {
                (Some(first), Some(last)) => (first.start, last.end),
                _ => {
                    let first = self.map.chunk_index(start, false);
                    let last = self.map.chunk_index(end, true);
                    (
                        self.map.original_time(start, first),
                        self.map.original_time(end, last),
                    )
                }
            };
            out.push(Segment {
                text: text.decode(&sub.tokens)?,
                start_s,
                end_s,
                // A window the DTW path does not cover gives NaN times (faster-whisper keeps
                // them); a time that is not a number cannot be returned, so such a word is not.
                words: sub
                    .words
                    .into_iter()
                    .filter(|tw| {
                        tw.start.is_finite() && tw.end.is_finite() && tw.probability.is_finite()
                    })
                    .map(|tw| Word {
                        text: tw.word,
                        start_s: tw.start,
                        end_s: tw.end,
                        probability: tw.probability as f32,
                    })
                    .collect(),
                avg_logprob: Some(w.avg_logprob),
                no_speech_prob: Some(w.no_speech_prob),
            });
        }
        Ok(collect_segments(out, self.audio_len_s))
    }
}
