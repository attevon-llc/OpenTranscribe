//! Per-element error scales of the accumulating kernels, for `parity::Scale::PerElement`
//! (WN plan section 3.2, "scaled excess").
//!
//! An accumulated value is accurate relative to the magnitudes of the terms it sums (Higham,
//! *Accuracy and Stability of Numerical Algorithms*, 2nd ed., section 3.1), so each element's
//! error is judged against the sum of its terms' absolute values, computed here from the same
//! inputs as the reference: `Σ|x·w| + |b|` for a GEMV, `Σ p·|v|` for attention and
//! `(|x - μ| + |μ|)·rstd·|w| + |b|` for a layer norm (the `|μ|` term is the mean's own
//! rounding, which a row far from zero carries into every output).

use super::dec::{self, CacheRef, Cross, Rounding, StepCall};
use super::ops::LAYER_NORM_EPS;
use crate::xkv::Half;

/// The scale of each output of `wenc_layernorm` over rows of `d`.
#[must_use]
pub fn layernorm(x: &[f32], d: usize, w: &[f32], b: &[f32]) -> Vec<f64> {
    layernorm_eps(x, d, w, b, LAYER_NORM_EPS)
}

/// The scale of each output of a layer norm with epsilon `eps` over rows of `d`:
/// `(|x - μ| + |μ|)·rstd·|w| + |b|`.
#[must_use]
pub fn layernorm_eps(x: &[f32], d: usize, w: &[f32], b: &[f32], eps: f64) -> Vec<f64> {
    let mut out = Vec::with_capacity(x.len());
    for row in x.chunks_exact(d) {
        let n = d as f64;
        let mean = row.iter().map(|v| f64::from(*v)).sum::<f64>() / n;
        let var = row
            .iter()
            .map(|v| (f64::from(*v) - mean).powi(2))
            .sum::<f64>()
            / n;
        let rstd = 1.0 / (var + eps).sqrt();
        for ((v, w), b) in row.iter().zip(w).zip(b) {
            let centred = (f64::from(*v) - mean).abs() + mean.abs();
            out.push(centred * rstd * f64::from(*w).abs() + f64::from(*b).abs());
        }
    }
    out
}

/// The scale of each output of `wdec_gemv_*`: `Σ|x[r][i]·w[o][i]| + |bias[o]|`.
#[must_use]
pub fn gemv(x: &[f32], inputs: usize, w: &[f32], bias: Option<&[f32]>) -> Vec<f64> {
    let mut out = Vec::with_capacity(x.len() / inputs.max(1) * (w.len() / inputs.max(1)));
    for row in x.chunks_exact(inputs) {
        for (o, weights) in w.chunks_exact(inputs).enumerate() {
            let terms: f64 = row
                .iter()
                .zip(weights)
                .map(|(a, b)| (f64::from(*a) * f64::from(*b)).abs())
                .sum();
            out.push(
                terms
                    + bias
                        .and_then(|b| b.get(o))
                        .map_or(0.0, |v| f64::from(*v).abs()),
            );
        }
    }
    out
}

/// `call` with its values read as their absolute values and nothing rounded: the attention of
/// [`dec`] then returns `Σ p·|v|`.
fn unrounded<'a>(call: &StepCall<'a>) -> StepCall<'a> {
    StepCall {
        rounding: Rounding::Fp32,
        ..*call
    }
}

/// The scale of each output of `wdec_self_attn`, `[rows][d]`: `Σ_j p_j·|v_j|` per column, zero
/// for rows that are not live.
#[must_use]
pub fn self_attn(call: &StepCall<'_>, qkv: &[f32], cache: &CacheRef<'_>) -> Vec<f64> {
    let magnitudes: Vec<f32> = cache.vc.iter().map(|v| v.abs()).collect();
    let cache = CacheRef {
        vc: &magnitudes,
        ..*cache
    };
    let mut out = vec![0.0f32; call.shape.rows * call.shape.d];
    dec::self_attn(&unrounded(call), qkv, &cache, &mut out);
    out.into_iter().map(f64::from).collect()
}

/// The scale of each output of `wdec_cross_combine`, `[rows][d]`: `Σ_j p_j·|v_j|` per column over
/// the window's frames, zero for rows that are not live.
#[must_use]
pub fn cross_attn(call: &StepCall<'_>, q: &[f32], cross: &Cross<'_>) -> Vec<f64> {
    let layout = cross.layout;
    let mut xkv = cross.xkv.to_vec();
    for slot in 0..layout.slots {
        for layer in 0..layout.layers {
            for head in 0..layout.heads {
                let at = layout.head_block(slot, layer, Half::V, head);
                if let Some(block) = xkv.get_mut(at..at + layout.frames * layout.head_dim) {
                    block.iter_mut().for_each(|v| *v = v.abs());
                }
            }
        }
    }
    let cross = Cross {
        xkv: &xkv,
        ..*cross
    };
    let mut out = vec![0.0f32; call.shape.rows * call.shape.d];
    dec::cross_attn(&unrounded(call), q, &cross, None, &mut out);
    out.into_iter().map(f64::from).collect()
}
