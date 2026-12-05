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

    fn finish(self, max_ulp: Option<u32>) -> Agreement {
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

/// Compares FP16 tensors element by element
///
/// # Errors
///
/// When the two slices differ in length
pub fn compare_f16(actual: &[f16], expected: &[f16]) -> Result<Agreement, ParityError> {
    check_lengths(actual.len(), expected.len())?;
    let mut sums = Sums::default();
    let mut max_ulp = 0;
    for (a, e) in actual.iter().zip(expected) {
        let ulp = ulp_distance_f16(*a, *e);
        max_ulp = max_ulp.max(ulp);
        sums.add(f64::from(*a), f64::from(*e), ulp == 0);
    }
    Ok(sums.finish(Some(max_ulp)))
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
    Ok(sums.finish(None))
}
