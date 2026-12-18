//! AlignAtt: the commit policy of live Whisper when `[live.redecode.whisper] commit_policy =
//! "align_att"`, the session half of `ufal/SimulStreaming`'s `PaddedAlignAttWhisper` (audio
//! buffer, emitted tokens, context) and `SimulWhisperOnline` at commit
//! `077ea37d5ab4ff98bc567e4507f140dc4e5d5ad6` (MIT; pins in `scripts/bench/live_goldens/refs.toml`).
//! Papi, Turchi and Negri, "AlignAtt", Interspeech 2023, arXiv:2305.11408.
//!
//! Every update decodes the whole buffer since the utterance began (or since the last trim),
//! with the tokens earlier updates emitted forced after the start sequence; the decoder's
//! cross-attention says where it stopped hearing audio, and the tokens before that point are
//! committed at once (`ot_whisper::alignatt` decides, on the engine's device thread). Nothing is
//! tentative: where LocalAgreement-2 ([`super::agreement`]) waits for a second answer to agree,
//! AlignAtt commits on the first.
//!
//! The buffer holds one chunk per update (the audio that arrived since the previous one) and the
//! tokens that update emitted. When it grows past `AUDIO_MAX_S` the oldest chunks leave it; their
//! tokens become context (the reference's `insert_audio`). An utterance starts with an empty
//! context, as the reference's voice-activity processor does at each speech start
//! (`refresh_segment(complete=True)`).
//!
//! Deviations from the reference:
//!
//! | Deviation | Why |
//! |---|---|
//! | A failed or dropped update leaves its chunk in the buffer with no tokens | the reference has no failed decode; the chunk keeps the one-to-one pairing of chunks and token groups that trimming relies on |
//! | The session's language is locked by the decoder ([`super::whisper`]), not identified again at every utterance | one language for the session, as LocalAgreement-2 sessions do |

use std::collections::VecDeque;

use ot_engine_asr::{AlignAttOutcome, AlignAttRequest};

use super::agreement::Update;
use super::decoder::{Decoded, TimedWord};
use crate::protocol::SAMPLE_RATE;

/// The longest buffer, seconds (`AlignAttConfig.audio_max_len`, 30 s: one Whisper window).
pub(crate) const AUDIO_MAX_S: f64 = 30.0;

/// The policy's settings a session needs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AlignAttConfig {
    /// Frames of 20 ms before the end of the audio where a token's attention stops the decode
    /// (`--frame_threshold`, 25).
    pub frame_threshold: u32,
}

impl Default for AlignAttConfig {
    fn default() -> Self {
        Self {
            frame_threshold: FRAME_THRESHOLD,
        }
    }
}

/// `simulstreaming_whisper.py --frame_threshold` default.
pub(crate) const FRAME_THRESHOLD: u32 = 25;

/// `AlignAttConfig.rewind_threshold`: an utterance's `last_attend_frame` starts at its negative.
const REWIND_THRESHOLD: i64 = 200;

/// One update's chunk: where it ends and the tokens its decode emitted.
#[derive(Debug, Clone)]
struct Chunk {
    end_sample: u64,
    tokens: Vec<u32>,
}

/// One utterance's AlignAtt state; the audio stays in the session ring.
#[derive(Debug, Clone)]
pub(crate) struct AlignAtt {
    cfg: AlignAttConfig,
    chunks: VecDeque<Chunk>,
    context: String,
    retire: Vec<u32>,
    last_attend_frame: i64,
    committed: Vec<TimedWord>,
    offset_s: f64,
    start_sample: u64,
}

impl AlignAtt {
    /// An empty state.
    #[must_use]
    pub(crate) fn new(cfg: AlignAttConfig) -> Self {
        Self {
            cfg,
            chunks: VecDeque::new(),
            context: String::new(),
            retire: Vec::new(),
            last_attend_frame: -REWIND_THRESHOLD,
            committed: Vec::new(),
            offset_s: 0.0,
            start_sample: 0,
        }
    }

    /// Starts an utterance whose buffer begins at `start_sample`, `offset_s` session seconds.
    pub(crate) fn begin(&mut self, offset_s: f64, start_sample: u64) {
        *self = Self::new(self.cfg);
        self.offset_s = offset_s;
        self.start_sample = start_sample;
    }

    /// The decode of the buffer up to `end_sample`, the utterance's last when `is_last`. Trims
    /// the buffer first when it would be longer than [`AUDIO_MAX_S`]; read
    /// [`Self::start_sample`] after it.
    pub(crate) fn request(&mut self, end_sample: u64, is_last: bool) -> AlignAttRequest {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "30 s of samples"
        )]
        let max = (AUDIO_MAX_S * f64::from(SAMPLE_RATE)) as u64;
        // The new chunk counts as one: at least it stays.
        while !self.chunks.is_empty() && end_sample.saturating_sub(self.start_sample) > max {
            let Some(first) = self.chunks.pop_front() else {
                break;
            };
            let removed_s = seconds(first.end_sample.saturating_sub(self.start_sample));
            #[expect(
                clippy::cast_possible_truncation,
                reason = "the reference's int(TOKENS_PER_SECOND * removed_len), toward zero"
            )]
            let frames = (50.0 * removed_s) as i64;
            self.last_attend_frame -= frames;
            self.retire.extend(first.tokens);
            self.start_sample = first.end_sample;
            self.offset_s += removed_s;
        }
        AlignAttRequest {
            context: self.context.clone(),
            retire: self.retire.clone(),
            forced: self
                .chunks
                .iter()
                .flat_map(|c| c.tokens.iter().copied())
                .collect(),
            last_attend_frame: self.last_attend_frame,
            is_last,
            frame_threshold: self.cfg.frame_threshold,
        }
    }

    /// Takes the decoder's answer for the buffer, which now ends at `end_sample`: every word it
    /// kept is committed. An answer without the policy's outcome is treated as a failed decode.
    pub(crate) fn update(&mut self, decoded: &Decoded, end_sample: u64) -> Update {
        let Some(outcome) = &decoded.alignatt else {
            self.missed(end_sample);
            return Update::default();
        };
        self.apply(outcome, end_sample);
        let committed: Vec<TimedWord> = decoded
            .words
            .iter()
            .map(|w| TimedWord {
                start: w.start + self.offset_s,
                end: w.end + self.offset_s,
                ..w.clone()
            })
            .collect();
        self.committed.extend(committed.iter().cloned());
        Update {
            committed,
            trimmed_at: None,
        }
    }

    fn apply(&mut self, outcome: &AlignAttOutcome, end_sample: u64) {
        self.chunks.push_back(Chunk {
            end_sample,
            tokens: outcome.tokens.clone(),
        });
        self.last_attend_frame = outcome.last_attend_frame;
        self.context.clone_from(&outcome.context);
        self.retire.clear();
    }

    /// The decode of the buffer up to `end_sample` failed or was dropped: its chunk stays, with
    /// no tokens.
    pub(crate) fn missed(&mut self, end_sample: u64) {
        self.chunks.push_back(Chunk {
            end_sample,
            tokens: Vec::new(),
        });
    }

    /// Every word committed since [`Self::begin`], append-only.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn committed(&self) -> &[TimedWord] {
        &self.committed
    }

    /// Absolute ring index of the buffer's first sample (it moves when the buffer is trimmed).
    #[must_use]
    pub(crate) const fn start_sample(&self) -> u64 {
        self.start_sample
    }
}

fn seconds(samples: u64) -> f64 {
    #[expect(clippy::cast_precision_loss, reason = "exact below 2^53 samples")]
    let s = samples as f64;
    s / f64::from(SAMPLE_RATE)
}

#[cfg(test)]
mod tests {
    use super::*;

    const S: u64 = SAMPLE_RATE as u64;

    fn answer(tokens: &[u32], words: &[(&str, f64, f64)], last_attend_frame: i64) -> Decoded {
        Decoded {
            words: words
                .iter()
                .map(|(t, a, b)| TimedWord {
                    start: *a,
                    end: *b,
                    text: (*t).to_owned(),
                    conf: 1.0,
                })
                .collect(),
            segment_ends: Vec::new(),
            alignatt: Some(AlignAttOutcome {
                tokens: tokens.to_vec(),
                last_attend_frame,
                context: String::new(),
            }),
        }
    }

    #[test]
    fn each_update_forces_what_the_earlier_ones_emitted_and_commits_its_words_at_once() {
        let mut a = AlignAtt::new(AlignAttConfig::default());
        a.begin(2.0, 2 * S);
        let first = a.request(3 * S, false);
        assert!(first.forced.is_empty() && first.context.is_empty() && !first.is_last);
        assert_eq!(first.last_attend_frame, -200);
        assert_eq!(first.frame_threshold, 25);
        let up = a.update(&answer(&[5, 6], &[(" hi", 0.1, 0.4)], 20), 3 * S);
        assert_eq!(up.committed.len(), 1);
        assert!(
            (up.committed[0].start - 2.1).abs() < 1e-9,
            "session seconds"
        );
        let second = a.request(4 * S, true);
        assert_eq!(second.forced, [5, 6]);
        assert_eq!(second.last_attend_frame, 20);
        assert!(second.is_last);
        a.update(&answer(&[7], &[(" there", 1.0, 1.3)], 70), 4 * S);
        let texts: Vec<&str> = a.committed().iter().map(|w| w.text.as_str()).collect();
        assert_eq!(texts, [" hi", " there"]);
    }

    #[test]
    fn a_buffer_past_30_s_drops_its_oldest_chunks_into_the_context() {
        let mut a = AlignAtt::new(AlignAttConfig::default());
        a.begin(0.0, 0);
        for (k, end) in [10, 20, 30].into_iter().enumerate() {
            a.request(end * S, false);
            let tokens = [u32::try_from(k).unwrap_or(0) + 1];
            a.update(&answer(&tokens, &[], 500), end * S);
        }
        // 35 s since the start: the first chunk (10 s) goes, its token becomes context, and the
        // attended frame moves back by 10 s of frames.
        let r = a.request(35 * S, false);
        assert_eq!(a.start_sample(), 10 * S);
        assert_eq!(r.retire, [1]);
        assert_eq!(r.forced, [2, 3]);
        assert_eq!(r.last_attend_frame, 500 - 500);
        // The backend folds the retired tokens into the context it returns.
        let mut d = answer(&[4], &[(" x", 24.0, 24.5)], 10);
        if let Some(o) = d.alignatt.as_mut() {
            o.context = " one".into();
        }
        let up = a.update(&d, 35 * S);
        assert!(
            (up.committed[0].start - 34.0).abs() < 1e-9,
            "offset moved by the trim"
        );
        let next = a.request(36 * S, false);
        assert!(next.retire.is_empty());
        assert_eq!(next.context, " one");
        assert_eq!(next.forced, [2, 3, 4]);
    }

    #[test]
    fn a_missed_update_keeps_its_chunk_without_tokens() {
        let mut a = AlignAtt::new(AlignAttConfig::default());
        a.begin(0.0, 0);
        a.request(20 * S, false);
        a.missed(20 * S);
        a.request(25 * S, false);
        a.update(&answer(&[9], &[], 0), 25 * S);
        // The failed chunk is the oldest and leaves first, with nothing to retire.
        let r = a.request(31 * S, false);
        assert_eq!(a.start_sample(), 20 * S);
        assert!(r.retire.is_empty());
        assert_eq!(r.forced, [9]);
    }
}
