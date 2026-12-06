//! `npool_mean` in the kernel's arithmetic (FP32 sums in token order, divided by the length).
//! Planted: the padded rows included in the mean.

use ot_nn::reference::pool::mean;

use crate::{compare_fp32, fails_by_margin, passes, values};

fn emulate(x: &[f32], lens: &[u32], seq: usize, d: usize, include_padding: bool) -> Vec<f32> {
    let mut out = vec![0.0f32; lens.len() * d];
    for (g, len) in lens.iter().enumerate() {
        let len = (*len as usize).min(seq);
        let rows = if include_padding { seq } else { len };
        for c in 0..d {
            let mut sum = 0.0f32;
            for t in 0..rows {
                sum += x[(g * seq + t) * d + c];
            }
            out[g * d + c] = sum / len.max(1) as f32;
        }
    }
    out
}

#[test]
fn masked_mean_passes_and_counting_padded_rows_fails() {
    let (seq, d, lens) = (128, 384, vec![128u32, 77, 1, 0]);
    let x = values(lens.len() * seq * d, 15, 1.0, 0.2);
    let want = mean(&x, &lens, seq, d);
    passes(
        "npool_mean",
        &compare_fp32(&emulate(&x, &lens, seq, d, false), &want),
    );
    fails_by_margin(
        "npool_mean",
        &compare_fp32(&emulate(&x, &lens, seq, d, true), &want),
        "padded rows included",
    );
}
