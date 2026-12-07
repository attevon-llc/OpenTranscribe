//! Symmetric INT8 quantization per row, the rule of the W8A8 encoder (quantization plan,
//! `docs/design/v080_quantization_plan.md` sections 5.2 and 5.7).
//!
//! One rule for both operands: the exporter applies it to each output row of a weight, the
//! device's `wenc_q8_rows` kernel to each row of activations. With `absmax` the largest
//! magnitude of the row, `scale = absmax / 127` and `q = clamp(rint(x · (127 / absmax)), -127,
//! 127)`, rounding half to even, so `x ≈ q · scale`: CTranslate2's symmetric per-row `int8`
//! rule (plan section 3). A row of zeros stores `scale = 0` and `q = 0`.
//!
//! Every step is one IEEE single-precision operation rounded to nearest (no fused multiply-add,
//! which Rust never contracts on the host), so the same bytes come out on every machine, and
//! the device kernels, written with libdevice's `_rn` intrinsics in the same order, give the
//! same bits: the kernel leg compares them for equality, [`dequantize`] likewise.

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

/// One output of an INT8 product back to FP16 bits: `f16(f32(acc) · sx · sw + bias)`, each
/// step rounded to nearest even, in the order of the device's `wenc_q8_dequant`.
#[must_use]
pub fn dequantize(acc: i32, sx: f32, sw: f32, bias: f32) -> u16 {
    #[expect(
        clippy::cast_precision_loss,
        reason = "round to nearest, as the device's __int2float_rn"
    )]
    let sum = acc as f32;
    half::f16::from_f32(sum * sx * sw + bias).to_bits()
}

/// The W8A8 product the device runs, on the host: each row of `x` (`rows × inputs` FP16 bits)
/// quantized by [`quantize_row`], an exact INT32 dot product with each row of `wq`
/// (`outputs × inputs`), and [`dequantize`] with the weight scales `sw` and the FP16 bias `b`.
/// Integer sums are exact, so the device's result is equal to this one bit for bit whatever
/// its tiling.
///
/// # Panics
///
/// When the lengths do not make that product (a caller's bug), or a sum overflows `i32`, which
/// `inputs ≤ 133,144` rules out (127² · inputs < 2³¹).
#[must_use]
pub fn linear_w8a8(x: &[u16], rows: usize, wq: &[i8], sw: &[f32], b: &[u16]) -> Vec<u16> {
    let outputs = sw.len();
    assert!(rows > 0 && x.len().is_multiple_of(rows), "whole rows");
    let inputs = x.len() / rows;
    assert_eq!(wq.len(), outputs * inputs, "weight shape");
    assert_eq!(b.len(), outputs, "bias shape");
    let mut q = vec![0i8; inputs];
    let mut y = Vec::with_capacity(rows * outputs);
    for row in x.chunks_exact(inputs) {
        let values: Vec<f32> = row
            .iter()
            .map(|v| half::f16::from_bits(*v).to_f32())
            .collect();
        let sx = quantize_row(&values, &mut q);
        for (o, w) in wq.chunks_exact(inputs).enumerate() {
            let acc: i32 = q
                .iter()
                .zip(w)
                .map(|(a, c)| i32::from(*a) * i32::from(*c))
                .sum();
            y.push(dequantize(
                acc,
                sx,
                sw[o],
                half::f16::from_bits(b[o]).to_f32(),
            ));
        }
    }
    y
}

#[cfg(test)]
mod tests {
    use super::{dequantize, linear_w8a8, quantize_row, quantize_rows};

    #[test]
    fn halves_round_to_even_and_a_zero_row_has_a_zero_scale() {
        let mut q = [0i8; 5];
        // absmax 254: inv = 0.5, so 1 -> 0.5 -> 0, 3 -> 1.5 -> 2, 5 -> 2.5 -> 2.
        let scale = quantize_row(&[254.0, 1.0, 3.0, 5.0, -1.0], &mut q);
        assert_eq!((scale, q), (2.0, [127, 0, 2, 2, 0]));
        let (q, scales) = quantize_rows(&[0.0, 0.0, -4.0, 2.0], 2);
        assert_eq!((q, scales), (vec![0, 0, -127, 64], vec![0.0, 4.0 / 127.0]));
    }

    #[test]
    fn the_host_product_is_the_exact_integer_sum_dequantized_once() {
        let x = [
            half::f16::from_f32(1.0).to_bits(),
            half::f16::from_f32(2.0).to_bits(),
        ];
        let b = [half::f16::from_f32(0.25).to_bits()];
        // x quantizes to [64, 127] (63.5 ties to 64) with sx = 2 / 127; acc = 64 - 127 = -63.
        let y = linear_w8a8(&x, 1, &[1, -1], &[0.5], &b);
        let want = half::f16::from_f32(-63.0f32 * (2.0 / 127.0) * 0.5 + 0.25).to_bits();
        assert_eq!(y, vec![want]);
        assert_eq!(dequantize(-63, 2.0 / 127.0, 0.5, 0.25), want);
    }
}
