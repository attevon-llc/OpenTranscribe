//! Host references of the `nhead` kernels.

/// `nhead_sigmoid`: `1 / (1 + exp(-x))` per value, in `f64`, FP32 out.
#[must_use]
pub fn sigmoid(x: &[f32]) -> Vec<f32> {
    x.iter()
        .map(|v| (1.0 / (1.0 + (-f64::from(*v)).exp())) as f32)
        .collect()
}

/// `nhead_softmax`: the softmax of each row of `n`, `ot_whisper`'s `softmax_inplace`
/// (max subtracted, `f64` inside).
#[must_use]
pub fn softmax(x: &[f32], n: usize) -> Vec<f32> {
    let mut out = x.to_vec();
    for row in out.chunks_exact_mut(n) {
        ot_whisper::reference::ops::softmax_inplace(row);
    }
    out
}
