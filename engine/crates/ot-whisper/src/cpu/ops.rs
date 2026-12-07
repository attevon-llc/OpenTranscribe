//! Element-wise operations of the CPU backend.
//!
//! The reference ([`crate::reference::ops`]) computes GELU's `erf` and softmax's `exp` in `f64`;
//! on a large model that is seconds per window (turbo's encoder takes about 1.4e9 `exp` and
//! 2.5e8 `erf` calls). Here they are `f32` through `libm` (pure Rust, so every host computes the
//! same bits, where the platform's `expf` may differ between C libraries), and each is checked
//! against the reference. Layer norm keeps the reference's `f64` statistics: it is a small share
//! of the work, so the reference function itself runs, on blocks of rows across the pool.

use ot_cpu::{Compute, CpuError};

use crate::reference::ops;

/// Exact GELU in `f32`, `x (1 + erf(x / √2)) / 2`, written `x erfc(-x / √2) / 2`: the same
/// function without `1 + erf`'s cancellation, which in `f32` loses every digit of the negative
/// tail (`gelu(-6.4)` is 4.8e-10, `1 + erff` gives 0).
#[must_use]
pub(crate) fn gelu(x: f32) -> f32 {
    0.5 * x * libm::erfcf(-x * std::f32::consts::FRAC_1_SQRT_2)
}

/// Softmax of one row in place after scaling it by `scale`: `f32` exponentials, an `f64` sum.
/// `scale` is attention's `head_dim^-0.5`, a power of two for every Whisper size, so scaling the
/// scores equals the reference's scaling of the queries bit for bit.
pub(crate) fn scaled_softmax(row: &mut [f32], scale: f32) {
    row.iter_mut().for_each(|v| *v *= scale);
    let max = row.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let mut sum = 0.0f64;
    for v in row.iter_mut() {
        *v = libm::expf(*v - max);
        sum += f64::from(*v);
    }
    let inv = 1.0 / sum;
    for v in row.iter_mut() {
        *v = (f64::from(*v) * inv) as f32;
    }
}

/// The reference's [`ops::layer_norm`] over rows of width `d`, blocks of rows across the pool.
///
/// # Errors
///
/// [`CpuError::Shape`] when `x` is not whole rows of `d`.
pub(crate) fn layer_norm(
    compute: &Compute,
    x: &[f32],
    d: usize,
    (w, b): &(Vec<f32>, Vec<f32>),
) -> Result<Vec<f32>, CpuError> {
    compute.map_rows(x, d, |rows, out| {
        out.copy_from_slice(&ops::layer_norm(rows, d, w, b));
        Ok(())
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gelu_agrees_with_the_reference_to_f32_rounding() {
        // Four ulps, plus 1e-8 absolute for the negative tail: there the f32 rounding of
        // `x / √2` alone moves `erfc` by `2 z²` ulps (about 16 at x = -4, where gelu is 1e-4).
        for i in -2000..2000 {
            let x = i as f32 * 0.005;
            let (ours, want) = (gelu(x), ops::gelu_erf(x));
            assert!(
                (ours - want).abs() <= 4.0 * f32::EPSILON * want.abs() + 1e-8,
                "gelu({x}): {ours} vs {want}"
            );
        }
    }

    #[test]
    fn softmax_agrees_with_the_reference() {
        let mut ours: Vec<f32> = (0..1500).map(|i| ((i as f32) * 0.37).sin() * 9.0).collect();
        let mut want: Vec<f32> = ours.iter().map(|v| v * 0.125).collect();
        scaled_softmax(&mut ours, 0.125);
        ops::softmax_inplace(&mut want);
        for (o, w) in ours.iter().zip(&want) {
            assert!((o - w).abs() <= 1e-6 * w.max(1e-3), "{o} vs {w}");
        }
    }

    #[test]
    fn layer_norm_is_the_reference_on_any_pool() -> Result<(), CpuError> {
        let d = 96;
        let x: Vec<f32> = (0..300 * d).map(|i| ((i as f32) * 0.173).sin()).collect();
        let wb = (vec![0.9f32; d], vec![0.1f32; d]);
        let want = ops::layer_norm(&x, d, &wb.0, &wb.1);
        for threads in [1, 3] {
            assert_eq!(layer_norm(&Compute::new(threads)?, &x, d, &wb)?, want);
        }
        Ok(())
    }
}
