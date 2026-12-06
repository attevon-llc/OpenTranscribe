//! Host references of the `npool` kernels.

use ot_whisper::reference::enc::round_f16;

/// `npool_mean`: `out[g][c] = Σ_{t < len} x[g][t][c] / max(len, 1)` with `len = min(lens[g],
/// seq)`, sums in `f64`, FP32 out; `x` is `[batch · seq, d]`.
#[must_use]
pub fn mean(x: &[f32], lens: &[u32], seq: usize, d: usize) -> Vec<f32> {
    let batch = lens.len();
    let mut out = vec![0.0f32; batch * d];
    for (g, len) in lens.iter().enumerate() {
        let len = (*len as usize).min(seq);
        for c in 0..d {
            let sum: f64 = (0..len).map(|t| f64::from(x[(g * seq + t) * d + c])).sum();
            out[g * d + c] = (sum / len.max(1) as f64) as f32;
        }
    }
    out
}

/// `npool_cls_tanh`: `tanh` of each value, rounded once to FP16.
#[must_use]
pub fn cls_tanh(x: &[f32]) -> Vec<f32> {
    x.iter()
        .map(|v| round_f16(f64::from(*v).tanh() as f32))
        .collect()
}

/// `npool_l2norm`: each row of `d` divided by `max(|row|₂, 1e-12)`, in `f64`, FP32 out.
#[must_use]
pub fn l2norm(x: &[f32], d: usize) -> Vec<f32> {
    let mut out = Vec::with_capacity(x.len());
    for row in x.chunks_exact(d) {
        let norm = row
            .iter()
            .map(|v| f64::from(*v).powi(2))
            .sum::<f64>()
            .sqrt()
            .max(1e-12);
        out.extend(row.iter().map(|v| (f64::from(*v) / norm) as f32));
    }
    out
}
