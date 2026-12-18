//! FP32 host references of the operations the Whisper kernels implement.
//!
//! Values are stored as `f32` exactly where PyTorch's FP32 Whisper stores a tensor (linear
//! outputs, GELU, residual sums, attention scores and probabilities); everything between is
//! computed in `f64`, so a difference from `transformers` is that side's rounding, not ours.
//! Layouts are the device's: row-major, channel-last activations `[rows][d]`, weights
//! `[outputs][inputs]` ([`crate::layout`]). These are what the per-kernel references of the
//! kernel tests check their kernels against; the model in [`super::model`] is built from them.

/// Layer-norm epsilon of every Whisper `nn.LayerNorm`.
pub(crate) const LAYER_NORM_EPS: f64 = 1e-5;

/// `f64` dot product with four partial sums (fixed order, so the result is reproducible).
#[must_use]
pub fn dot(a: &[f32], b: &[f32]) -> f64 {
    let mut sums = [0.0f64; 4];
    let (a4, b4) = (a.chunks_exact(4), b.chunks_exact(4));
    let tail: f64 = a4
        .remainder()
        .iter()
        .zip(b4.remainder())
        .map(|(x, y)| f64::from(*x) * f64::from(*y))
        .sum();
    for (x, y) in a4.zip(b4) {
        for lane in 0..4 {
            sums[lane] += f64::from(x[lane]) * f64::from(y[lane]);
        }
    }
    (sums[0] + sums[1]) + (sums[2] + sums[3]) + tail
}

/// `x · wᵀ + b` for `x: [rows][inputs]`, `w: [outputs][inputs]`, `b: [outputs]`.
#[must_use]
pub fn linear(x: &[f32], inputs: usize, w: &[f32], b: Option<&[f32]>) -> Vec<f32> {
    let outputs = w.len() / inputs.max(1);
    let mut out = Vec::with_capacity(x.len() / inputs.max(1) * outputs);
    for row in x.chunks_exact(inputs) {
        for (o, w_row) in w.chunks_exact(inputs).enumerate() {
            let bias = b.and_then(|b| b.get(o)).map_or(0.0, |v| f64::from(*v));
            out.push((dot(row, w_row) + bias) as f32);
        }
    }
    out
}

/// `nn.LayerNorm` over the last dimension `d`: biased variance, epsilon [`LAYER_NORM_EPS`].
#[must_use]
pub(crate) fn layer_norm(x: &[f32], d: usize, weight: &[f32], bias: &[f32]) -> Vec<f32> {
    layer_norm_eps(x, d, weight, bias, LAYER_NORM_EPS)
}

/// `nn.LayerNorm` over the last dimension `d` with epsilon `eps`: biased variance, statistics in
/// `f64`. Other encoders reuse it with their config's `layer_norm_eps`: `ot-encoder` at BERT's 1e-12 and
/// DeBERTa's 1e-7.
#[must_use]
pub fn layer_norm_eps(x: &[f32], d: usize, weight: &[f32], bias: &[f32], eps: f64) -> Vec<f32> {
    let mut out = Vec::with_capacity(x.len());
    for row in x.chunks_exact(d) {
        let n = row.len() as f64;
        let mean = row.iter().map(|v| f64::from(*v)).sum::<f64>() / n;
        let var = row
            .iter()
            .map(|v| (f64::from(*v) - mean).powi(2))
            .sum::<f64>()
            / n;
        let inv = 1.0 / (var + eps).sqrt();
        for ((v, w), b) in row.iter().zip(weight).zip(bias) {
            out.push(((f64::from(*v) - mean) * inv * f64::from(*w) + f64::from(*b)) as f32);
        }
    }
    out
}

/// Exact GELU, `x Φ(x) = x (1 + erf(x / √2)) / 2` (`nn.GELU()` with `approximate='none'`).
#[must_use]
pub fn gelu_erf(x: f32) -> f32 {
    let x = f64::from(x);
    (0.5 * x * (1.0 + libm::erf(x * std::f64::consts::FRAC_1_SQRT_2))) as f32
}

/// In-place element-wise sum, the residual add.
pub fn add_inplace(acc: &mut [f32], x: &[f32]) {
    for (a, b) in acc.iter_mut().zip(x) {
        *a += *b;
    }
}

/// conv1's im2col: features `[channels][frames]` (mel-major, as the front end writes them) to
/// `[frames][3 * channels]`, tap-major, zero padding of one frame on each side.
#[must_use]
pub(crate) fn im2col_conv1(features: &[f32], channels: usize, frames: usize) -> Vec<f32> {
    let mut out = vec![0.0; frames * 3 * channels];
    for t in 0..frames {
        for k in 0..3 {
            let Some(src) = (t + k).checked_sub(1).filter(|s| *s < frames) else {
                continue;
            };
            for c in 0..channels {
                out[(t * 3 + k) * channels + c] = features[c * frames + src];
            }
        }
    }
    out
}

/// conv2's im2col: `[frames][d]` channel-last to `[frames / 2][3 * d]`, stride 2, tap-major,
/// zero padding of one frame on each side.
#[must_use]
pub(crate) fn im2col_conv2(x: &[f32], frames: usize, d: usize) -> Vec<f32> {
    let outputs = frames.div_ceil(2);
    let mut out = vec![0.0; outputs * 3 * d];
    for t in 0..outputs {
        for k in 0..3 {
            let Some(src) = (2 * t + k).checked_sub(1).filter(|s| *s < frames) else {
                continue;
            };
            let dst = (t * 3 + k) * d;
            out[dst..dst + d].copy_from_slice(&x[src * d..(src + 1) * d]);
        }
    }
    out
}

/// One attention call: queries `[q_rows][d]` against keys and values `[k_rows][d]`, `heads`
/// heads of `d / heads` columns each, without a mask (the decoder attends to the keys it has).
pub(crate) struct Attention<'a> {
    /// Queries, already projected.
    pub q: &'a [f32],
    /// Keys.
    pub k: &'a [f32],
    /// Values.
    pub v: &'a [f32],
    /// Model width.
    pub d: usize,
    /// Head count.
    pub heads: usize,
}

impl std::fmt::Debug for Attention<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Attention")
            .field("d", &self.d)
            .field("heads", &self.heads)
            .finish_non_exhaustive()
    }
}

impl Attention<'_> {
    /// `softmax((q · s) kᵀ) v` per head, with `s = head_dim^-0.5` applied to the projected
    /// queries first, as `WhisperAttention` does (`modeling_whisper.py:309`). When `probs` is
    /// given it receives the probabilities `[heads][q_rows][k_rows]`.
    #[must_use]
    pub(crate) fn run(&self, mut probs: Option<&mut Vec<f32>>) -> Vec<f32> {
        let (d, heads) = (self.d, self.heads.max(1));
        let hd = d / heads;
        let scale = (hd as f32).powf(-0.5);
        let k_rows = self.k.len() / d;
        let q_rows = self.q.len() / d;
        let mut out = vec![0.0f32; self.q.len()];
        if let Some(p) = probs.as_deref_mut() {
            p.clear();
            p.reserve(heads * q_rows * k_rows);
        }
        let mut scores = vec![0.0f32; k_rows];
        let mut acc = vec![0.0f64; hd];
        for h in 0..heads {
            let cols = h * hd..(h + 1) * hd;
            for i in 0..q_rows {
                let q: Vec<f32> = self.q[i * d..(i + 1) * d][cols.clone()]
                    .iter()
                    .map(|v| v * scale)
                    .collect();
                for (j, s) in scores.iter_mut().enumerate() {
                    *s = dot(&q, &self.k[j * d..(j + 1) * d][cols.clone()]) as f32;
                }
                softmax_inplace(&mut scores);
                acc.fill(0.0);
                for (j, p) in scores.iter().enumerate() {
                    let v = &self.v[j * d..(j + 1) * d][cols.clone()];
                    for (a, x) in acc.iter_mut().zip(v) {
                        *a += f64::from(*p) * f64::from(*x);
                    }
                }
                for (o, a) in out[i * d..(i + 1) * d][cols.clone()].iter_mut().zip(&acc) {
                    *o = *a as f32;
                }
                if let Some(p) = probs.as_deref_mut() {
                    p.extend_from_slice(&scores);
                }
            }
        }
        out
    }
}

/// Numerically stable softmax of one row, in place.
pub fn softmax_inplace(row: &mut [f32]) {
    let max = row.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let sum: f64 = row.iter().map(|v| (f64::from(*v - max)).exp()).sum();
    for v in row.iter_mut() {
        *v = ((f64::from(*v - max)).exp() / sum) as f32;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conv_by_im2col_equals_the_direct_convolution() {
        // conv1 over 2 channels and 5 frames, 3 output channels, against the textbook loop.
        let (c, t, o) = (2, 5, 3);
        let x: Vec<f32> = (0..c * t).map(|i| (i as f32 * 0.37).sin()).collect();
        let w: Vec<f32> = (0..o * c * 3).map(|i| (i as f32 * 0.11).cos()).collect();
        let tap = crate::layout::conv_tap_major(&w, o, c, 3);
        let got = linear(&im2col_conv1(&x, c, t), 3 * c, &tap, None);
        for out_t in 0..t {
            for oc in 0..o {
                let mut want = 0.0f64;
                for ic in 0..c {
                    for k in 0..3 {
                        let src = out_t as isize + k as isize - 1;
                        if (0..t as isize).contains(&src) {
                            want += f64::from(w[(oc * c + ic) * 3 + k])
                                * f64::from(x[ic * t + src as usize]);
                        }
                    }
                }
                assert!((f64::from(got[out_t * o + oc]) - want).abs() < 1e-6);
            }
        }
    }

    #[test]
    fn stride_two_im2col_reads_frames_2t_minus_1_to_2t_plus_1() {
        let x: Vec<f32> = (0..5).map(|v| v as f32 + 1.0).collect(); // 5 frames, d = 1
        assert_eq!(
            im2col_conv2(&x, 5, 1),
            vec![0.0, 1.0, 2.0, 2.0, 3.0, 4.0, 4.0, 5.0, 0.0]
        );
    }

    #[test]
    fn gelu_matches_known_values() {
        assert_eq!(gelu_erf(0.0), 0.0);
        assert!((gelu_erf(1.0) - 0.841_344_7).abs() < 1e-7);
        assert!((gelu_erf(-3.0) + 0.004_049_694).abs() < 1e-8);
    }
}
