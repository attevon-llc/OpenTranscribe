//! FP32 host references of the encoder operations.
//!
//! The ones Whisper's reference already has are re-exported from `ot_whisper::reference::ops`
//! (one implementation: `dot`, `linear`, the exact-erf GELU, the residual add, the row softmax and
//! the layer norm with its epsilon as a parameter). New here is what Whisper's attention does
//! not do: keys past a row's length masked, and the scale applied to the scores rather than the
//! queries (`eager_attention_forward`, `modeling_bert.py`: `matmul(q, kᵀ) * scaling`, then the
//! additive mask, softmax, `matmul(p, v)`). Values are stored as `f32` where PyTorch stores a
//! tensor and computed in `f64` between, as in `ot-whisper`.

pub use ot_whisper::reference::ops::{
    add_inplace, dot, gelu_erf, layer_norm_eps, linear, softmax_inplace,
};

/// `LN(x + residual)` in place: the post-LN residual form of every BERT-family block
/// (`BertSelfOutput`, `BertOutput`, DistilBERT's `sa_layer_norm` / `output_layer_norm`).
pub fn add_layer_norm(
    x: &mut Vec<f32>,
    residual: &[f32],
    d: usize,
    ln: (&[f32], &[f32]),
    eps: f64,
) {
    add_inplace(x, residual);
    *x = layer_norm_eps(x, d, ln.0, ln.1, eps);
}

/// Self-attention of one row from its fused projection `qkv: [seq][3d]` (Q, K, V thirds), keys
/// at positions `>= len` masked. Every query position is computed, padding included, as
/// `transformers` does; the result is `[seq][d]` with the heads concatenated.
#[must_use]
pub fn self_attention(qkv: &[f32], seq: usize, len: usize, d: usize, heads: usize) -> Vec<f32> {
    let hd = d / heads.max(1);
    let scale = (hd as f32).powf(-0.5);
    let len = len.min(seq);
    let row = |t: usize, part: usize| &qkv[t * 3 * d + part * d..t * 3 * d + (part + 1) * d];
    let mut out = vec![0.0f32; seq * d];
    let mut scores = vec![0.0f32; len];
    let mut acc = vec![0.0f64; hd];
    for h in 0..heads {
        let cols = h * hd..(h + 1) * hd;
        for i in 0..seq {
            let q = &row(i, 0)[cols.clone()];
            for (j, s) in scores.iter_mut().enumerate() {
                *s = (dot(q, &row(j, 1)[cols.clone()]) as f32) * scale;
            }
            softmax_inplace(&mut scores);
            acc.fill(0.0);
            for (j, p) in scores.iter().enumerate() {
                for (a, v) in acc.iter_mut().zip(&row(j, 2)[cols.clone()]) {
                    *a += f64::from(*p) * f64::from(*v);
                }
            }
            for (o, a) in out[i * d..(i + 1) * d][cols.clone()].iter_mut().zip(&acc) {
                *o = *a as f32;
            }
        }
    }
    out
}

/// `tanh`, rounded once from `f64`.
#[must_use]
pub fn tanh(x: f32) -> f32 {
    f64::from(x).tanh() as f32
}

/// `1 / (1 + e^-x)`, rounded once from `f64`.
#[must_use]
pub fn sigmoid(x: f32) -> f32 {
    (1.0 / (1.0 + (-f64::from(x)).exp())) as f32
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn masked_keys_do_not_change_valid_outputs() {
        // Two rows that agree on the first two positions and differ in the padded third must
        // give the same attention output at every position when len = 2.
        let (d, seq) = (4, 3);
        let mut a: Vec<f32> = (0..seq * 3 * d).map(|i| (i as f32 * 0.37).sin()).collect();
        let first = self_attention(&a, seq, 2, d, 2);
        for v in &mut a[2 * 3 * d..] {
            *v += 5.0;
        }
        let second = self_attention(&a, seq, 2, d, 2);
        assert_eq!(first[..2 * d], second[..2 * d]);
    }

    #[test]
    fn one_key_gives_its_value() {
        let qkv = [0.3, -1.0, 2.0, 0.5, 7.0, -3.0];
        assert_eq!(self_attention(&qkv, 1, 1, 2, 1), vec![7.0, -3.0]);
    }
}
