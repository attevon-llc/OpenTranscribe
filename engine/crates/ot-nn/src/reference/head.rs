//! Host references of the `nhead` kernels.

/// `1 / (1 + e^-x)` in `f64`: the one logistic function of the host references.
pub(crate) fn sigmoid_f64(x: f64) -> f64 {
    1.0 / (1.0 + (-x).exp())
}

/// `1 / (1 + e^-x)` of one value, rounded once from `f64`.
#[must_use]
pub fn sigmoid_one(x: f32) -> f32 {
    sigmoid_f64(f64::from(x)) as f32
}

/// `nhead_sigmoid`: `1 / (1 + exp(-x))` per value, in `f64`, FP32 out.
#[must_use]
pub fn sigmoid(x: &[f32]) -> Vec<f32> {
    x.iter().copied().map(sigmoid_one).collect()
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
