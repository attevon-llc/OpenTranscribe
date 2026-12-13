//! `npool_mean` in the kernel's arithmetic (FP32 sums in token order, divided by the length).
//! Planted: the padded rows included in the mean.

use ot_nn::reference::pool::mean;

use crate::blocked::BlockedSum;
use crate::{compare_fp32, fails_by_margin, passes, values};

fn emulate(x: &[f32], lens: &[u32], seq: usize, d: usize, include_padding: bool) -> Vec<f32> {
    let mut out = vec![0.0f32; lens.len() * d];
    for (g, len) in lens.iter().enumerate() {
        let len = (*len as usize).min(seq);
        let rows = if include_padding { seq } else { len };
        for c in 0..d {
            let mut sum = BlockedSum::new();
            for t in 0..rows {
                sum.add(x[(g * seq + t) * d + c]);
            }
            out[g * d + c] = sum.finish() / len.max(1) as f32;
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

#[test]
fn a_column_of_two_to_the_24_then_ones_keeps_its_ones() {
    // 512 rows of 2^15 (FP16 holds no 2^24 itself), then 1,000 ones: an FP32 sum in token order
    // stops at 2^24; in blocks the ones of later blocks add up and the mean is exact.
    let (seq, d) = (1_512, 2);
    let x: Vec<f32> = (0..seq)
        .flat_map(|t| [if t < 512 { 32768.0 } else { 1.0 }, 0.0])
        .collect();
    let lens = [seq as u32];
    let want = mean(&x, &lens, seq, d);
    assert_eq!(want[0], (16_777_216.0 + 1_000.0) / 1_512.0);
    passes(
        "npool_mean",
        &compare_fp32(&emulate(&x, &lens, seq, d, false), &want),
    );
}
