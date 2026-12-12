//! One decoded window to its segments on the file's timeline, as faster-whisper 1.2.1's batched
//! pipeline does it with `word_timestamps=True` and v0.7.0 then cleans it:
//!
//! 1. the alignment matrix through the model's DTW (`ot_whisper::align`, CTranslate2's unless
//!    the manifest's `word_timing` says otherwise) into `find_alignment`'s word
//!    timings ([`crate::whisper::word_timings`]), over the tokenizer's word split (a model whose
//!    spaces are tokens of their own has its pauses timed, then dropped:
//!    [`crate::whisper::join_pauses`]);
//! 2. `add_word_timestamps` for the window's one segment (`without_timestamps=True` makes one
//!    per window) with the file's `last_speech_timestamp`, carried from window to window in
//!    decode order;
//! 3. `restore_speech_timestamps` through every speech chunk of the file;
//! 4. v0.7.0's `_collect_segments` ([`crate::whisper::post`]).
//!
//! Windows must be handed over in index order, which is why the executor puts results back in
//! order per job before calling [`FileTimeline::window`].

use ot_whisper::align::AlignMatrix;

use super::filters::{WindowFacts, drops_hallucination, normalise_text};
use super::text::WhisperText;
use crate::descriptors::WordNormaliser;
use crate::error::AsrError;
use crate::types::{Segment, Word};
use crate::whisper::post::collect_segments;
use crate::whisper::words::FRAMES_PER_SECOND;
use crate::whisper::{
    Alignment, SpeechTimestampsMap, Subsegment, TimedWord, WindowSegments, WordSpacing,
    add_word_timestamps, join_pauses, split_to_word_tokens, word_timings,
};

/// The file-level state of the word timing of one job.
///
/// A window is timed in two steps. [`time`](Self::time) runs the alignment and the word timing
/// on the speech timeline, which carries state from window to window in decode order;
/// [`restore`](Self::restore) maps the words to the file through every speech chunk of the file
/// and clamps them to its length. The second step needs the whole file
/// ([`place`](Self::place)): a word can end past its window's speech and so map through the
/// next window's first chunk. A job opened while its plan grows times each window as it is
/// decoded and restores it once the job is sealed.
#[derive(Debug)]
pub struct FileTimeline {
    file: Option<PlacedFile>,
    last_speech: f64,
    hallucination_silence_s: Option<f64>,
    normaliser: WordNormaliser,
}

/// The file's speech chunks and length.
#[derive(Debug)]
struct PlacedFile {
    map: SpeechTimestampsMap,
    audio_len_s: f64,
}

/// A window timed on the speech timeline, waiting for [`FileTimeline::restore`].
#[derive(Debug)]
pub struct TimedWindow {
    subsegments: Vec<TimedSubsegment>,
    avg_logprob: f32,
    no_speech_prob: f32,
}

#[derive(Debug)]
struct TimedSubsegment {
    text: String,
    start: f64,
    end: f64,
    words: Vec<TimedWord>,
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
        let mut timeline = Self::unplaced();
        timeline.place(chunks, audio_len_s);
        timeline
    }

    /// The timeline of a file not yet complete: windows can be timed, not restored.
    #[must_use]
    pub fn unplaced() -> Self {
        Self {
            file: None,
            last_speech: 0.0,
            hallucination_silence_s: None,
            normaliser: WordNormaliser::None,
        }
    }

    /// The file is complete: `chunks` are all its speech chunks and it is `audio_len_s` long.
    pub fn place(&mut self, chunks: &[[u64; 2]], audio_len_s: f64) {
        self.file = Some(PlacedFile {
            map: SpeechTimestampsMap::new(chunks),
            audio_len_s,
        });
    }

    /// Whether [`place`](Self::place) has been called.
    #[must_use]
    pub fn is_placed(&self) -> bool {
        self.file.is_some()
    }

    /// Drops a window's segment that `hallucination_silence_threshold` (seconds) says Whisper
    /// invented over silence ([`super::filters`]); `None`, the default, keeps every segment.
    /// The rule reads the file's length, so such a timeline times a window only once placed.
    #[must_use]
    pub fn with_hallucination_silence(mut self, threshold_s: Option<f64>) -> Self {
        self.hallucination_silence_s = threshold_s;
        self
    }

    /// Applies the model's word normaliser to the text and words it returns.
    #[must_use]
    pub fn with_word_normaliser(mut self, normaliser: WordNormaliser) -> Self {
        self.normaliser = normaliser;
        self
    }

    /// The segments of the next window in decode order, before calibration: [`time`](Self::time)
    /// then [`restore`](Self::restore).
    ///
    /// # Errors
    ///
    /// As [`time`](Self::time) and [`restore`](Self::restore).
    pub fn window(
        &mut self,
        text: &WhisperText,
        language: &str,
        w: &DecodedWindow<'_>,
    ) -> Result<Vec<Segment>, AsrError> {
        let timed = self.time(text, language, w)?;
        self.restore(timed)
    }

    /// The next window in decode order, timed on the speech timeline.
    ///
    /// # Errors
    ///
    /// [`AsrError::Backend`] when the matrix is not a DTW input or the tokenizer fails, or when
    /// the hallucination rule is on and the file is not placed yet.
    #[expect(
        clippy::cast_possible_truncation,
        reason = "int(offset * 100) as faster-whisper takes the seek; probabilities are f32"
    )]
    pub fn time(
        &mut self,
        text: &WhisperText,
        language: &str,
        w: &DecodedWindow<'_>,
    ) -> Result<TimedWindow, AsrError> {
        let content_s = match (self.hallucination_silence_s, &self.file) {
            (None, _) => None,
            (Some(_), Some(file)) => Some(file.audio_len_s),
            (Some(_), None) => {
                return Err(AsrError::Backend(
                    "the hallucination rule needs the file's length before a window is timed"
                        .into(),
                ));
            }
        };
        let eot = text.manifest().tokens.eot;
        let text_tokens: Vec<u32> = w.tokens.iter().copied().filter(|t| *t < eot).collect();
        let untimed = carries_no_timing(w.alignment);
        let native = w
            .alignment
            .alignment_for(&text.manifest().word_timing, &text_tokens)
            .map_err(|e| AsrError::Backend(format!("alignment: {e}")))?;
        let alignment = Alignment {
            pairs: native.pairs,
            text_token_probs: native.text_token_probs,
        };
        let mut with_eot = text_tokens.clone();
        with_eot.push(eot);
        let (words, word_tokens) =
            split_to_word_tokens(&with_eot, eot, language, text.spacing(), |ids| {
                text.decode(ids)
            })?;
        let mut timings = word_timings(&words, &word_tokens, &alignment);
        if text.spacing() == WordSpacing::Separate {
            timings = join_pauses(timings, |w| &mut w.word);
        }
        let previous_speech = self.last_speech;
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
            if untimed {
                forget_times(&mut sub);
            }
            let decoded = text.decode(&sub.tokens)?;
            if sub.words.is_empty() && !decoded.trim().is_empty() {
                // The tokenizer's split gave no word to time (its bytes never formed one
                // complete character before the end token): the text is one word over the
                // window, so the segment keeps its text with a valid time.
                sub.words.push(TimedWord {
                    word: decoded.clone(),
                    start: f64::NAN,
                    end: f64::NAN,
                    probability: f64::NAN,
                });
            }
            repair_word_times(&mut sub, w.offset_s, w.offset_s + w.duration_s);
            if let (Some(threshold), Some(content_s)) = (self.hallucination_silence_s, content_s)
                && drops_hallucination(
                    &sub,
                    &WindowFacts {
                        offset_s: w.offset_s,
                        duration_s: w.duration_s,
                        last_speech_s: previous_speech,
                        content_s,
                    },
                    threshold,
                )
            {
                self.last_speech = previous_speech;
                continue;
            }
            if untimed {
                self.last_speech = sub.end;
            }
            out.push(TimedSubsegment {
                text: decoded,
                start: round3(sub.start),
                end: round3(sub.end),
                words: sub.words,
            });
        }
        Ok(TimedWindow {
            subsegments: out,
            avg_logprob: w.avg_logprob,
            no_speech_prob: w.no_speech_prob,
        })
    }

    /// A timed window's segments on the file's timeline.
    ///
    /// # Errors
    ///
    /// [`AsrError::Backend`] when the file is not placed yet.
    #[expect(
        clippy::cast_possible_truncation,
        reason = "word probabilities are f32 on the wire"
    )]
    pub fn restore(&self, timed: TimedWindow) -> Result<Vec<Segment>, AsrError> {
        let Some(file) = &self.file else {
            return Err(AsrError::Backend(
                "a window cannot reach the file's timeline before the file is placed".into(),
            ));
        };
        let normaliser = self.normaliser;
        let mut out = Vec::with_capacity(timed.subsegments.len());
        for mut sub in timed.subsegments {
            file.map.restore_words(&mut sub.words);
            let (start_s, end_s) = match (sub.words.first(), sub.words.last()) {
                (Some(first), Some(last)) => (first.start, last.end),
                _ => {
                    let first = file.map.chunk_index(sub.start, false);
                    let last = file.map.chunk_index(sub.end, true);
                    (
                        file.map.original_time(sub.start, first),
                        file.map.original_time(sub.end, last),
                    )
                }
            };
            out.push(Segment {
                text: normalise_text(normaliser, &sub.text),
                start_s,
                end_s,
                words: sub
                    .words
                    .into_iter()
                    .map(|tw| Word {
                        text: normalise_text(normaliser, &tw.word),
                        start_s: tw.start,
                        end_s: tw.end,
                        probability: tw.probability as f32,
                    })
                    .collect(),
                avg_logprob: Some(timed.avg_logprob),
                no_speech_prob: Some(timed.no_speech_prob),
            });
        }
        Ok(collect_segments(out, file.audio_len_s))
    }
}

/// Whether the window's alignment holds no finite value at all, so its DTW path says nothing
/// about time. Every value counts as 0 then ([`AlignMatrix::alignment_for`]) and the path walks
/// every token on the first frame: each word would end where it starts and the segment, ending
/// where it starts, would be dropped with all its text. The device's FP16 alignment does this
/// when a head's cropped attention of a token rounds to 0 (distil-large-v3.5 on short windows:
/// 11 of 65 windows of AMI IB4001 lost every word), so such a window's words are spread over it
/// instead ([`repair_word_times`]), as the words a path does not reach are. A matrix with any
/// finite value is timed as before.
fn carries_no_timing(alignment: &AlignMatrix) -> bool {
    !alignment.values.is_empty() && alignment.non_finite() == alignment.values.len()
}

/// Marks every word of `sub` as untimed, and its bounds, which then follow its words.
fn forget_times(sub: &mut Subsegment) {
    if sub.words.is_empty() {
        return;
    }
    for word in &mut sub.words {
        (word.start, word.end) = (f64::NAN, f64::NAN);
    }
    (sub.start, sub.end) = (f64::NAN, f64::NAN);
}

/// Gives every word of `sub` a finite time inside `[from, to]` (the window on the speech
/// timeline) and a finite probability. A word the DTW path does not reach (more tokens than the
/// window has frames) has NaN times in faster-whisper, which keeps them; a time that is not a
/// number cannot be returned, and dropping the word would leave text without words, which fails
/// the job. So each run of such words shares the time between the last timed word's end (or
/// `from`) and the next timed word's start (or `to`) evenly, in order, and an unknown
/// probability is 0. The segment's bounds follow its words.
fn repair_word_times(sub: &mut Subsegment, from: f64, to: f64) {
    let words = &mut sub.words;
    let timed = |w: &TimedWord| w.start.is_finite() && w.end.is_finite();
    let mut i = 0;
    while i < words.len() {
        if timed(&words[i]) {
            i += 1;
            continue;
        }
        let run_end = (i..words.len())
            .find(|&k| timed(&words[k]))
            .unwrap_or(words.len());
        let lo = if i == 0 { from } else { words[i - 1].end }.clamp(from, to);
        let hi = words.get(run_end).map_or(to, |w| w.start).clamp(lo, to);
        #[expect(
            clippy::cast_precision_loss,
            reason = "a window has far fewer than 2^52 words"
        )]
        let step = (hi - lo) / (run_end - i) as f64;
        for (n, w) in words[i..run_end].iter_mut().enumerate() {
            #[expect(clippy::cast_precision_loss, reason = "as above")]
            let start = lo + step * n as f64;
            (w.start, w.end) = (start, start + step);
        }
        i = run_end;
    }
    for w in words.iter_mut() {
        if !w.probability.is_finite() {
            w.probability = 0.0;
        }
    }
    if let (Some(first), Some(last)) = (words.first(), words.last()) {
        if !sub.start.is_finite() {
            sub.start = first.start;
        }
        if !sub.end.is_finite() {
            sub.end = last.end;
        }
    }
}
