//! Host reference of the alignment kernels: `walign_norm` with `walign_post` ([`post`]) and
//! `wsearch_token_prob` ([`token_prob`]).
//!
//! It is CTranslate2 4.8.4's `align` after the teacher-forced pass (`src/models/whisper.cc:
//! 386-560`), in the kernels' operation order, so the FP32 form equals CTranslate2 on CPU and
//! the FP16 form rounds where the kernels (and CTranslate2's FP16 tensors) store:
//!
//! 1. each alignment head's attention of each token, cropped to the window's encoder frames and
//!    renormalised over them: `q = round(p · (1 / Σ p))` (upstream softmaxes the cropped
//!    scores; the decoder captures probabilities over every frame, the same distribution);
//! 2. z-normalised over the tokens per head and frame, `LayerNorm(-2, 0)`: mean and
//!    `max(E[q²] - mean², 0)` with epsilon 0 (`src/cpu/kernels.cc:499-530`). A model whose
//!    [`AlignPost::normalise`] is off skips step 2 and step 1's renormalisation: its authors'
//!    transformers fork crops the captured attention and filters it as it is
//!    (`generation_whisper.py`, `_extract_token_timestamps`: `weights[..., : num_frames // 2]`,
//!    the z-normalisation only `if self.generation_config.legacy`);
//! 3. a median filter of [`AlignPost::median_width`] (7 for Whisper) over frames with reflect
//!    padding, passed through when the window has at most `width / 2` frames
//!    (`src/ops/median_filter_cpu.cc`);
//! 4. the mean over the heads, `round(Σ / heads)` (`src/ops/mean_cpu.cc`), over the heads whose
//!    value is finite (NaN when none is). This is the one step that is not CTranslate2's: in FP16
//!    a head can lose its whole cropped distribution. Step 1 divides captured probabilities by
//!    their sum over the window's frames; when a head puts nearly all of a token's attention on
//!    the zero-padded frames past a short window (distil-large-v3.5's layer-1 heads do), every
//!    in-window probability of that token rounds to 0 in FP16, the sum is 0, and the head is NaN
//!    at every frame after step 2. CTranslate2 softmaxes the cropped scores and never sees it;
//!    upstream's plain mean would carry that one head's NaN into every cell of the matrix, which
//!    leaves the window's words without any timing (measured on AMI dev: 11 of 65 windows of
//!    IB4001 lost all their words). With every head finite this is the plain mean, bit for bit;
//! 5. rows `first ..= tokens - 2` kept: `<|notimestamps|>` and every text token, the rows DTW
//!    reads (`compute_alignments`).
//!
//! Token probabilities are a softmax over the ids below `<|endoftext|>`, gathered at the next
//! token, 0 for an id at or past it (`:494-502`). The alignment's DTW runs on [`post`]'s matrix.

use super::search::Arithmetic;

/// The filter width Whisper aligns with (`median_filter_width=7`).
pub(crate) const MEDIAN_WIDTH: usize = 7;

/// The median filter widths the `walign_post` kernel runs.
pub(crate) const MEDIAN_WIDTHS: [usize; 2] = [3, MEDIAN_WIDTH];

/// The per-model steps of the post-processing; the default is CTranslate2's, which every model
/// but a fine-tune with word-timing settings of its own aligns with
/// ([`crate::manifest::WordTiming`]).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AlignPost {
    /// Step 2, the z-normalisation over the tokens.
    pub normalise: bool,
    /// Step 3's filter width, one of `MEDIAN_WIDTHS`.
    pub median_width: usize,
}

impl Default for AlignPost {
    fn default() -> Self {
        Self {
            normalise: true,
            median_width: MEDIAN_WIDTH,
        }
    }
}

/// One replayed window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AlignItem {
    /// Tokens of the replayed sequence: start sequence, `<|notimestamps|>`, text, end token.
    pub tokens: usize,
    /// The start sequence's length: the index of `<|notimestamps|>`, the first row kept.
    pub first: usize,
    /// Encoder frames of the window (`num_frames / 2`).
    pub frames: usize,
}

impl AlignItem {
    /// Rows of the output matrix: `<|notimestamps|>` and the text tokens.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.tokens.saturating_sub(self.first + 1)
    }
}

/// Why [`post`] cannot run.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum AlignError {
    /// The attention does not hold `tokens × heads × stride` values, or the item does not fit.
    #[error("alignment input: {0}")]
    Shape(&'static str),
}

/// The post-processed alignment matrix `[rows][frames]` of one item from its captured attention
/// `probs`, `[tokens][heads][stride]` (`stride >= frames`, the capture's frames per row).
///
/// # Errors
///
/// [`AlignError::Shape`] for a buffer or item that does not fit.
pub fn post(
    probs: &[f32],
    (heads, stride): (usize, usize),
    item: AlignItem,
    settings: AlignPost,
    arithmetic: Arithmetic,
) -> Result<Vec<f32>, AlignError> {
    let AlignItem {
        tokens: n,
        frames: nf,
        ..
    } = item;
    if heads == 0 || probs.len() != n * heads * stride {
        return Err(AlignError::Shape(
            "the attention is not tokens × heads × stride",
        ));
    }
    if nf > stride || item.first >= n {
        return Err(AlignError::Shape(
            "frames past the stride or no row to keep",
        ));
    }
    if !MEDIAN_WIDTHS.contains(&settings.median_width) {
        return Err(AlignError::Shape(
            "a median filter width the kernel does not run",
        ));
    }
    if nf == 0 {
        return Ok(Vec::new());
    }
    let z = if settings.normalise {
        normalise(probs, heads, stride, item, arithmetic)
    } else {
        probs.iter().map(|p| arithmetic.round(*p)).collect()
    };
    let at = |i: usize, h: usize, f: usize| (i * heads + h) * stride + f;
    let (width, rank) = (settings.median_width, settings.median_width / 2);
    let mut out = Vec::with_capacity(item.rows() * nf);
    for i in item.first..item.first + item.rows() {
        for f in 0..nf {
            let (mut acc, mut finite) = (0.0f32, 0usize);
            for h in 0..heads {
                let value = if nf > rank {
                    let mut window: Vec<f32> = (0..width)
                        .map(|d| z[at(i, h, reflect(f + d, rank, nf))])
                        .collect();
                    window.sort_by(f32::total_cmp);
                    window[rank]
                } else {
                    z[at(i, h, f)]
                };
                if value.is_finite() {
                    acc += value;
                    finite += 1;
                }
            }
            #[expect(clippy::cast_precision_loss, reason = "a head count is far below 2^24")]
            out.push(if finite == 0 {
                f32::NAN
            } else {
                arithmetic.round(acc / finite as f32)
            });
        }
    }
    Ok(out)
}

/// Steps 1 and 2: renormalised over the cropped frames, z-normalised over the tokens.
fn normalise(
    probs: &[f32],
    heads: usize,
    stride: usize,
    item: AlignItem,
    arithmetic: Arithmetic,
) -> Vec<f32> {
    let AlignItem {
        tokens: n,
        frames: nf,
        ..
    } = item;
    let at = |i: usize, h: usize, f: usize| (i * heads + h) * stride + f;
    let inverse: Vec<f32> = (0..n * heads)
        .map(|ih| 1.0 / probs[ih * stride..ih * stride + nf].iter().sum::<f32>())
        .collect();
    let q = |i: usize, h: usize, f: usize| {
        arithmetic.round(probs[at(i, h, f)] * inverse[i * heads + h])
    };
    #[expect(
        clippy::cast_precision_loss,
        reason = "a token count is far below 2^24"
    )]
    let count = n as f32;
    let mut out = vec![0.0f32; probs.len()];
    for h in 0..heads {
        for f in 0..nf {
            let (mut s, mut ss) = (0.0f32, 0.0f32);
            for i in 0..n {
                let v = q(i, h, f);
                s += v;
                ss += v * v;
            }
            let mean = s / count;
            let rstd = 1.0 / (ss / count - mean * mean).max(0.0).sqrt();
            for i in 0..n {
                out[at(i, h, f)] = arithmetic.round((q(i, h, f) - mean) * rstd);
            }
        }
    }
    out
}

/// Tap `j - rank` of an axis of `depth > rank` frames for `j` in `f .. f + 2 rank + 1`,
/// reflected at both ends without repeating the edge (`src/ops/median_filter_cpu.cc`).
fn reflect(j: usize, rank: usize, depth: usize) -> usize {
    let read = j.abs_diff(rank);
    if read >= depth {
        2 * depth - read - 2
    } else {
        read
    }
}

/// The probability of `next` under a softmax of `logits` over the ids below `eot`; 0 for an id
/// at or past `eot`.
#[must_use]
pub fn token_prob(logits: &[f32], next: u32, eot: u32, arithmetic: Arithmetic) -> f32 {
    let text: Vec<f32> = logits
        .iter()
        .take(eot as usize)
        .map(|x| arithmetic.round(*x))
        .collect();
    let max = text.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let sum: f32 = text.iter().map(|x| (x - max).exp()).sum();
    text.get(next as usize)
        .map_or(0.0, |x| arithmetic.round((x - max).exp() * (1.0 / sum)))
}
