//! Symmetric INT8 quantization per row, the rule of the W8A8 encoder (quantization plan,
//! `docs/design/v080_quantization_plan.md` sections 5.2 and 5.7).
//!
//! One rule for both operands: the exporter applies it to each output row of a weight, and the
//! W8A8 encoder to each row of activations. With `absmax` the largest
//! magnitude of the row, `scale = absmax / 127` and `q = clamp(rint(x · (127 / absmax)), -127,
//! 127)`, rounding half to even, so `x ≈ q · scale`: CTranslate2's symmetric per-row `int8`
//! rule (plan section 3). A row of zeros stores `scale = 0` and `q = 0`.
//!
//! Every step is one IEEE single-precision operation rounded to nearest (no fused multiply-add,
//! which Rust never contracts on the host), so the same bytes come out on every machine.

/// The largest INT8 magnitude used; -128 is never produced, so the range is symmetric.
pub const Q_MAX: f32 = 127.0;

/// Quantizes `row` into `q` (same length) and returns its scale.
///
/// # Panics
///
/// When `q` is not as long as `row` (a caller's bug).
pub fn quantize_row(row: &[f32], q: &mut [i8]) -> f32 {
    assert_eq!(
        row.len(),
        q.len(),
        "a quantized row is as long as its source"
    );
    let absmax = row.iter().fold(0.0f32, |m, v| m.max(v.abs()));
    if absmax == 0.0 {
        q.fill(0);
        return 0.0;
    }
    let inv = Q_MAX / absmax;
    for (out, v) in q.iter_mut().zip(row) {
        // In range after the clamp, so the cast is exact.
        *out = (v * inv).round_ties_even().clamp(-Q_MAX, Q_MAX) as i8;
    }
    absmax / Q_MAX
}

/// Quantizes each row of `values` (`rows × cols`, row-major) and returns `(q, scales)`.
///
/// # Panics
///
/// When `cols` is zero or does not divide `values.len()` (a caller's bug).
#[must_use]
pub fn quantize_rows(values: &[f32], cols: usize) -> (Vec<i8>, Vec<f32>) {
    assert!(cols > 0 && values.len().is_multiple_of(cols), "whole rows");
    let mut q = vec![0i8; values.len()];
    let scales = values
        .chunks_exact(cols)
        .zip(q.chunks_exact_mut(cols))
        .map(|(row, out)| quantize_row(row, out))
        .collect();
    (q, scales)
}
