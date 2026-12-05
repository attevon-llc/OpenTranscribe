//! Element-wise agreement of one tensor with its oracle.

use half::f16;

use super::ParityError;

/// How closely a tensor agrees with the oracle's
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Agreement {
    /// Number of elements compared
    pub n: usize,
    /// Largest distance in FP16 steps; `None` for FP32 data, where the unit has no meaning
    pub max_ulp: Option<u32>,
    /// Largest [`scaled_excess`]: error beyond one FP16 step over the element's scale; `None`
    /// for FP32 data and for comparisons without a [`Scale::PerElement`]
    pub max_scaled_excess: Option<f64>,
    /// Elements that are not equal
    pub differing: usize,
    /// `|actual - expected|₂ / |expected|₂`; zero when both are zero, infinite when only the oracle is
    pub rel_l2: f64,
    /// Largest `|actual - expected|`; NaN as soon as any element disagrees with a NaN
    pub max_abs: f64,
}

impl Agreement {
    /// Share of elements that differ at all
    pub fn differing_fraction(&self) -> f64 {
        if self.n == 0 {
            0.0
        } else {
            self.differing as f64 / self.n as f64
        }
    }
}

/// Distance between two FP16 values in representable steps
///
/// `+0` and `-0` are the same value. Identical bit patterns agree even if they are NaN; a NaN
/// against anything else is `u32::MAX`, so it can never pass a limit.
pub fn ulp_distance_f16(a: f16, b: f16) -> u32 {
    if a.to_bits() == b.to_bits() {
        return 0;
    }
    if a.is_nan() || b.is_nan() {
        return u32::MAX;
    }
    ordered(a).abs_diff(ordered(b))
}

/// Maps the sign-magnitude bits onto a line where neighbours differ by one
fn ordered(value: f16) -> i32 {
    let bits = value.to_bits();
    let magnitude = i32::from(bits & 0x7fff);
    if bits & 0x8000 == 0 {
        magnitude
    } else {
        -magnitude
    }
}

/// Size of one FP16 step at magnitude `magnitude` (finite, not negative): the subnormal step below
/// 2^-14, `2^(e - 10)` in the binade `[2^e, 2^(e+1))` above it.
fn fp16_step_at(magnitude: f64) -> f64 {
    let exponent = magnitude.log2().floor().clamp(-14.0, 15.0) as i32;
    2f64.powi(exponent - 10)
}

/// How an FP16 comparison scales each element's error (WN plan section 3.2, "scaled excess")
#[derive(Debug, Clone, Copy)]
pub enum Scale<'a> {
    /// No scale: plain ulp distance only; [`Agreement::max_scaled_excess`] is `None`
    Plain,
    /// One positive magnitude per element, from the f64 reference: the sum of the absolute
    /// values of the terms the element accumulates (`Σ|x·w|` for a GEMV, `Σ p·|v|` for
    /// attention, the layer norm's `(|x - μ| + |μ|)·rstd·|w| + |b|`)
    PerElement(&'a [f64]),
}

/// The error of `actual` beyond one FP16 step of `expected`, divided by the element's `scale`
///
/// An accumulated value is accurate relative to the terms it sums, not to itself (Higham,
/// *Accuracy and Stability of Numerical Algorithms*, 2nd ed., section 3.1: `|fl(xᵀy) - xᵀy| <=
/// γₙ |x|ᵀ|y|`), so a value that cancels to near zero carries its terms' absolute error. One step
/// of `expected` is the final rounding's own flip and is not counted; what is left, over the
/// scale, is the `γ` the comparison needed. Equal bits give 0; a NaN against anything else, or
/// an excess over a non-positive or non-finite scale, gives infinity, which no limit passes.
pub fn scaled_excess(actual: f16, expected: f16, scale: f64) -> f64 {
    let plain = ulp_distance_f16(actual, expected);
    if plain == 0 {
        return 0.0;
    }
    if plain == u32::MAX {
        return f64::INFINITY;
    }
    let e = f64::from(expected);
    let excess = ((f64::from(actual) - e).abs() - fp16_step_at(e.abs())).max(0.0);
    if excess == 0.0 {
        0.0
    } else if scale.is_finite() && scale > 0.0 {
        excess / scale
    } else {
        f64::INFINITY
    }
}

/// Running sums of one comparison
#[derive(Default)]
struct Sums {
    n: usize,
    differing: usize,
    diff_sq: f64,
    expected_sq: f64,
    max_abs: f64,
}

impl Sums {
    fn add(&mut self, actual: f64, expected: f64, same: bool) {
        let diff = if same { 0.0 } else { (actual - expected).abs() };
        self.n += 1;
        self.differing += usize::from(!same);
        self.diff_sq += diff * diff;
        self.expected_sq += expected * expected;
        self.max_abs = if diff.is_nan() || self.max_abs.is_nan() {
            f64::NAN
        } else {
            self.max_abs.max(diff)
        };
    }

    fn finish(self, max_ulp: Option<u32>, max_scaled_excess: Option<f64>) -> Agreement {
        let rel_l2 = if self.diff_sq == 0.0 {
            0.0
        } else if self.expected_sq == 0.0 {
            f64::INFINITY
        } else {
            (self.diff_sq / self.expected_sq).sqrt()
        };
        Agreement {
            n: self.n,
            max_ulp,
            max_scaled_excess,
            differing: self.differing,
            rel_l2,
            max_abs: self.max_abs,
        }
    }
}

fn check_lengths(actual: usize, expected: usize) -> Result<(), ParityError> {
    if actual == expected {
        Ok(())
    } else {
        Err(ParityError::LengthMismatch { actual, expected })
    }
}

/// Compares FP16 tensors element by element; with [`Scale::PerElement`] it also takes
/// [`Agreement::max_scaled_excess`] ([`scaled_excess`])
///
/// # Errors
///
/// When the two slices, or a per-element scale, differ in length
pub fn compare_f16(
    actual: &[f16],
    expected: &[f16],
    scale: Scale<'_>,
) -> Result<Agreement, ParityError> {
    check_lengths(actual.len(), expected.len())?;
    if let Scale::PerElement(scales) = scale {
        check_lengths(scales.len(), expected.len())?;
    }
    let mut sums = Sums::default();
    let (mut max_ulp, mut max_excess) = (0, 0.0f64);
    for (i, (a, e)) in actual.iter().zip(expected).enumerate() {
        let ulp = ulp_distance_f16(*a, *e);
        max_ulp = max_ulp.max(ulp);
        if let Scale::PerElement(scales) = scale {
            max_excess = max_excess.max(scaled_excess(*a, *e, scales[i]));
        }
        sums.add(f64::from(*a), f64::from(*e), ulp == 0);
    }
    let excess = matches!(scale, Scale::PerElement(_)).then_some(max_excess);
    Ok(sums.finish(Some(max_ulp), excess))
}

/// Compares FP32 tensors element by element; there is no ulp figure for FP32
///
/// # Errors
///
/// When the two slices differ in length
pub fn compare_f32(actual: &[f32], expected: &[f32]) -> Result<Agreement, ParityError> {
    check_lengths(actual.len(), expected.len())?;
    let mut sums = Sums::default();
    for (a, e) in actual.iter().zip(expected) {
        let same = a == e || a.to_bits() == e.to_bits();
        sums.add(f64::from(*a), f64::from(*e), same);
    }
    Ok(sums.finish(None, None))
}
