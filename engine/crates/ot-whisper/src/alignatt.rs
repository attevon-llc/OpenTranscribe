//! AlignAtt: where a streaming decode stops trusting its tokens, read from the decoder's
//! cross-attention (Papi, Turchi and Negri, "AlignAtt: Using Attention-based Audio-Translation
//! Alignments as a Guide for Simultaneous Speech Translation", Interspeech 2023,
//! arXiv:2305.11408).
//!
//! The port is of the policy as `ufal/SimulStreaming` runs it for Whisper: `PaddedAlignAttWhisper.
//! infer` in `simulstreaming/whisper/simul_whisper/simul_whisper.py` at commit
//! `077ea37d5ab4ff98bc567e4507f140dc4e5d5ad6` (MIT; the pin and the file's sha256 are in
//! `scripts/bench/live_goldens/refs.toml`). At every decoding step the alignment heads' cross-attention
//! over all rows fed so far is normalised per frame over the rows (mean and population standard
//! deviation), median-filtered along the frames with width 7 (`whisper.timing.median_filter`,
//! reflect padding), averaged over the heads and cropped to the frames that hold audio; the newest
//! row's most attended frame is where the token just chosen looks. When that frame is within
//! `frame_threshold` frames of the end of the audio the token is dropped and decoding stops: the
//! model is guessing about audio it has not heard yet. A frame that jumps back by more than
//! `rewind_threshold` frames from the previous one ("the attention fails") drops everything the
//! update decoded.
//!
//! [`decide`] applies those rules after the fact to a decode the lane ran to its end with its
//! attention captured ([`crate::lane::LaneWindow::capture`]). Decoding is causal, so the tokens and
//! the attention up to the stop are the ones a decode that stopped there would have produced;
//! the decisions are the reference's, step for step. What the device spends after the stop is the
//! only difference.
//!
//! Deviations from the reference:
//!
//! | Deviation | Why |
//! |---|---|
//! | The special-token test before a rewind compares with the model's `<|endoftext|>` id | the reference hard-codes 50257, the multilingual models' `<|endoftext|>`; equal for them |
//! | A decode the lane stopped at its step limit keeps every token | the reference loops to 448 tokens in all; the lane allows CTranslate2's 224 new ones, which a window of at most 30 s does not reach |

use crate::align::HeadAttention;

/// Encoder frames per second (`whisper.audio.TOKENS_PER_SECOND`).
pub const FRAMES_PER_SECOND: u32 = 50;

/// Width of the median filter along the frames (`median_filter(attn, 7)` in the reference).
const MEDIAN_WIDTH: usize = 7;

/// The policy's constants. The defaults are the reference's command line defaults
/// (`simulstreaming_whisper.py`, `--frame_threshold 25`; `AlignAttConfig.rewind_threshold` 200).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AlignAttConfig {
    /// A token whose most attended frame is this close to the end of the audio, in frames, is
    /// dropped and decoding stops.
    pub frame_threshold: u32,
    /// The same at the last update of an utterance (the reference's literal 4).
    pub last_frame_threshold: u32,
    /// A most attended frame this many frames before the previous one drops the update.
    pub rewind_threshold: u32,
}

impl Default for AlignAttConfig {
    fn default() -> Self {
        Self {
            frame_threshold: 25,
            last_frame_threshold: 4,
            rewind_threshold: 200,
        }
    }
}

impl AlignAttConfig {
    /// `last_attend_frame` before the first update of an utterance (`-rewind_threshold`).
    #[must_use]
    pub(crate) fn first_attend_frame(&self) -> i64 {
        -i64::from(self.rewind_threshold)
    }
}

/// One decode to judge.
#[derive(Debug, Clone, Copy)]
pub struct Decode<'a> {
    /// What the row captured while it decoded.
    pub capture: &'a HeadAttention,
    /// The tokens it was fed before the first choice: context, start sequence, forced tokens.
    pub prompt: &'a [u32],
    /// The tokens it chose, `<|endoftext|>` excluded.
    pub generated: &'a [u32],
    /// Encoder frames that hold audio (`content_mel_len`: samples / 320).
    pub content_frames: usize,
    /// Whether this is the utterance's last update (its audio is complete).
    pub is_last: bool,
    /// The most attended frame of the previous update's last step, or
    /// `AlignAttConfig::first_attend_frame`.
    pub last_attend_frame: i64,
    /// Ids at or above this are special tokens (`<|endoftext|>`).
    pub special_from: u32,
}

/// What the policy keeps of a decode.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Decision {
    /// The generated tokens kept, from the first.
    pub keep: usize,
    /// The most attended frame of the step that chose each kept token.
    pub frames: Vec<u32>,
    /// The value of `last_attend_frame` the next update starts from.
    pub last_attend_frame: i64,
    /// The attention jumped back: nothing is kept and the next update starts afresh.
    pub rewound: bool,
}

/// Why a decode cannot be judged.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum AlignAttError {
    /// The capture does not hold the positions the prompt and the tokens say were fed.
    #[error("a capture of {positions} positions for a prompt of {prompt} and {generated} tokens")]
    Positions {
        /// Positions captured.
        positions: usize,
        /// Prompt tokens.
        prompt: usize,
        /// Tokens chosen.
        generated: usize,
    },
    /// No frame holds audio, or more do than the capture has.
    #[error("{content} frames of audio in a capture of {frames}")]
    Frames {
        /// Frames of audio.
        content: usize,
        /// Frames captured.
        frames: usize,
    },
}

/// Applies the policy to `decode` (module docs).
///
/// # Errors
///
/// [`AlignAttError`] for a capture that does not fit the prompt, the tokens or the audio.
pub fn decide(decode: &Decode<'_>, cfg: &AlignAttConfig) -> Result<Decision, AlignAttError> {
    let (capture, prompt, generated) = (decode.capture, decode.prompt, decode.generated);
    // The step choosing token `k` fed position `prompt - 1 + k`; a decode that ended on
    // `<|endoftext|>` took one step more than it has tokens.
    let steps = (capture.positions + 1).checked_sub(prompt.len());
    let ended = match steps {
        Some(s) if !prompt.is_empty() && s == generated.len() + 1 => true,
        Some(s) if !prompt.is_empty() && s == generated.len() && s > 0 => false,
        _ => {
            return Err(AlignAttError::Positions {
                positions: capture.positions,
                prompt: prompt.len(),
                generated: generated.len(),
            });
        }
    };
    let content = decode.content_frames;
    if content == 0 || content > capture.frames {
        return Err(AlignAttError::Frames {
            content,
            frames: capture.frames,
        });
    }
    let mut attended = Attended::new(capture, content);
    Ok(judge(decode, cfg, ended, |row| attended.most_attended(row)))
}

/// The reference's decoding loop over the most attended frame of each step's row, which
/// `frame_of` gives: `ended` when the decode chose `<|endoftext|>` after its tokens.
fn judge(
    decode: &Decode<'_>,
    cfg: &AlignAttConfig,
    ended: bool,
    mut frame_of: impl FnMut(usize) -> u32,
) -> Decision {
    let (prompt, generated) = (decode.prompt, decode.generated);
    let threshold = i64::from(if decode.is_last {
        cfg.last_frame_threshold
    } else {
        cfg.frame_threshold
    });
    let content = i64::try_from(decode.content_frames).unwrap_or(i64::MAX);
    let mut last = decode.last_attend_frame;
    let mut frames = Vec::with_capacity(generated.len());
    for k in 0..generated.len() + usize::from(ended) {
        let row = prompt.len() - 1 + k;
        let frame = frame_of(row);
        if k == generated.len() {
            // The step that chose `<|endoftext|>`: the decode is complete.
            break;
        }
        let at = i64::from(frame);
        if !decode.is_last && last - at > i64::from(cfg.rewind_threshold) {
            let fed = if k == 0 {
                prompt[row]
            } else {
                generated[k - 1]
            };
            if fed >= decode.special_from {
                last = at;
            } else {
                return Decision {
                    keep: 0,
                    frames: Vec::new(),
                    last_attend_frame: cfg.first_attend_frame(),
                    rewound: true,
                };
            }
        } else {
            last = at;
        }
        if content - at <= threshold {
            return Decision {
                keep: k,
                frames,
                last_attend_frame: last,
                rewound: false,
            };
        }
        frames.push(frame);
    }
    Decision {
        keep: generated.len(),
        frames,
        last_attend_frame: last,
        rewound: false,
    }
}

/// The most attended frame of each row, from the per-frame sums over the rows so far.
struct Attended<'a> {
    capture: &'a HeadAttention,
    content: usize,
    rows: usize,
    sum: Vec<f64>,
    sum_sq: Vec<f64>,
    filtered: Vec<f64>,
    window: [f64; MEDIAN_WIDTH],
}

impl<'a> Attended<'a> {
    fn new(capture: &'a HeadAttention, content: usize) -> Self {
        let cells = capture.heads * capture.frames;
        Self {
            capture,
            content,
            rows: 0,
            sum: vec![0.0; cells],
            sum_sq: vec![0.0; cells],
            filtered: vec![0.0; content],
            window: [0.0; MEDIAN_WIDTH],
        }
    }

    /// The most attended frame of `row`, over rows `0..=row` (rows are added once, in order).
    fn most_attended(&mut self, row: usize) -> u32 {
        let (heads, frames) = (self.capture.heads, self.capture.frames);
        while self.rows <= row {
            for h in 0..heads {
                let line = self.capture.row(self.rows, h);
                let at = h * frames;
                for (f, v) in line.iter().enumerate() {
                    let v = f64::from(*v);
                    self.sum[at + f] += v;
                    self.sum_sq[at + f] += v * v;
                }
            }
            self.rows += 1;
        }
        #[expect(clippy::cast_precision_loss, reason = "at most 448 rows")]
        let n = self.rows as f64;
        self.filtered.fill(0.0);
        for h in 0..heads {
            let line = self.capture.row(row, h);
            let at = h * frames;
            let z = |g: usize| {
                let mean = self.sum[at + g] / n;
                let var = (self.sum_sq[at + g] / n - mean * mean).max(0.0);
                (f64::from(line[g]) - mean) / var.sqrt()
            };
            for f in 0..self.content {
                let value = if frames <= MEDIAN_WIDTH / 2 {
                    z(f)
                } else {
                    for (j, slot) in self.window.iter_mut().enumerate() {
                        *slot = z(reflect(f + j, frames));
                    }
                    self.window.sort_unstable_by(nan_last);
                    self.window[MEDIAN_WIDTH / 2]
                };
                self.filtered[f] += value;
            }
        }
        // The mean over the heads has the same argmax as the sum.
        let mut best = 0;
        for (f, v) in self.filtered.iter().enumerate().skip(1) {
            let b = self.filtered[best];
            if *v > b || (v.is_nan() && !b.is_nan()) {
                best = f;
            }
        }
        u32::try_from(best).unwrap_or(u32::MAX)
    }
}

/// Index `i - 3` of a line of `n` frames padded by reflection on both sides (`F.pad(...,
/// mode="reflect")`: the edge is not repeated).
fn reflect(i: usize, n: usize) -> usize {
    let half = MEDIAN_WIDTH / 2;
    if i < half {
        half - i
    } else if i - half >= n {
        2 * (n - 1) - (i - half)
    } else {
        i - half
    }
}

/// `torch.sort` order: NaN after every number.
fn nan_last(a: &f64, b: &f64) -> std::cmp::Ordering {
    a.partial_cmp(b)
        .unwrap_or_else(|| a.is_nan().cmp(&b.is_nan()))
}

#[cfg(test)]
mod tests;
