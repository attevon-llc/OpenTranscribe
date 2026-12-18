//! Host reference of `nattn_flash_lens_h64` and `_h32`: per item, per head,
//! `softmax(scale · q kᵀ) v` over the item's first `lens[g]` keys.

use ot_whisper::reference::ops::{dot, softmax_inplace};

/// One call: `batch` items of `seq` positions, model width `d` in heads of `head_dim`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LenAttention {
    /// Items.
    pub batch: usize,
    /// Positions per item, padding included.
    pub seq: usize,
    /// Model width, a multiple of `head_dim`.
    pub d: usize,
    /// Head width: 64 or 32.
    pub head_dim: usize,
    /// The score scale, `1 / sqrt(head_dim)` for every model here.
    pub scale: f32,
}

impl LenAttention {
    /// `1 / sqrt(head_dim)`, rounded to `f32`, as `transformers` computes it in Python floats.
    #[must_use]
    pub fn default_scale(head_dim: usize) -> f32 {
        (1.0 / (head_dim as f64).sqrt()) as f32
    }
}

/// The attention of each item of `qkv` (`[batch · seq, 3d]`, Q then K then V) as
/// `[batch · seq, d]`. Every query row is computed, padded ones too; keys at or past
/// `min(lens[g], seq)` are masked; an item of length 0 gives zeros. Scores are
/// `f32(dot · scale)` with the dot in `f64`, the softmax and `P · V` in `f64`.
#[must_use]
pub fn masked(qkv: &[f32], lens: &[u32], shape: LenAttention) -> Vec<f32> {
    masked_with_bias(qkv, lens, shape, |_, _, _| 0.0)
}

/// [`masked`] with `bias(head, query, key)` added to each scaled score before the softmax:
/// scores are `f32(dot · scale + bias)` (`modeling_mpnet.py`, `MPNetSelfAttention`: the scaled
/// scores plus the position bias, then the mask).
#[must_use]
pub(crate) fn masked_with_bias(
    qkv: &[f32],
    lens: &[u32],
    shape: LenAttention,
    bias: impl Fn(usize, usize, usize) -> f64,
) -> Vec<f32> {
    let LenAttention {
        batch,
        seq,
        d,
        head_dim,
        scale,
    } = shape;
    let row = |g: usize, t: usize| &qkv[(g * seq + t) * 3 * d..][..3 * d];
    let mut out = vec![0.0f32; batch * seq * d];
    let mut acc = vec![0.0f64; head_dim];
    for g in 0..batch {
        let valid = (lens[g] as usize).min(seq);
        if valid == 0 {
            continue;
        }
        let mut scores = vec![0.0f32; valid];
        for head in 0..d / head_dim {
            let cols = head * head_dim..(head + 1) * head_dim;
            for i in 0..seq {
                let q = &row(g, i)[cols.clone()];
                for (j, s) in scores.iter_mut().enumerate() {
                    let k = &row(g, j)[d..2 * d][cols.clone()];
                    *s = (dot(q, k) * f64::from(scale) + bias(head, i, j)) as f32;
                }
                softmax_inplace(&mut scores);
                acc.fill(0.0);
                for (j, p) in scores.iter().enumerate() {
                    let v = &row(g, j)[2 * d..][cols.clone()];
                    for (a, x) in acc.iter_mut().zip(v) {
                        *a += f64::from(*p) * f64::from(*x);
                    }
                }
                let dst = &mut out[(g * seq + i) * d..][cols.clone()];
                for (y, a) in dst.iter_mut().zip(&acc) {
                    *y = *a as f32;
                }
            }
        }
    }
    out
}
