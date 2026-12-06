//! The embedding metric of the parity sets (plan section 3.1, row 14: cosine per chunk).
//!
//! Element-wise agreement (relative L2, max-abs, ulp) is `ot_whisper::parity`'s and is used from
//! there; what it does not have is the per-row cosine an embedding is judged by.

use ot_whisper::parity::ParityError;

/// The cosine of every row pair of `ours` and `expected`, both `[rows][dim]`, in `f64`.
///
/// # Errors
///
/// [`ParityError::LengthMismatch`] when the two differ in length or are not whole rows of `dim`.
pub fn row_cosines(ours: &[f32], expected: &[f32], dim: usize) -> Result<Vec<f64>, ParityError> {
    if ours.len() != expected.len() || dim == 0 || !ours.len().is_multiple_of(dim) {
        return Err(ParityError::LengthMismatch {
            actual: ours.len(),
            expected: expected.len(),
        });
    }
    Ok(ours
        .chunks_exact(dim)
        .zip(expected.chunks_exact(dim))
        .map(|(a, b)| {
            let dot: f64 = a
                .iter()
                .zip(b)
                .map(|(x, y)| f64::from(*x) * f64::from(*y))
                .sum();
            let norm = |v: &[f32]| v.iter().map(|x| f64::from(*x).powi(2)).sum::<f64>().sqrt();
            dot / (norm(a) * norm(b)).max(f64::MIN_POSITIVE)
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parallel_rows_score_one_and_orthogonal_rows_zero() {
        let got = row_cosines(&[1.0, 0.0, 2.0, 2.0], &[3.0, 0.0, -1.0, 1.0], 2).unwrap();
        assert_eq!(got, vec![1.0, 0.0]);
        assert!(row_cosines(&[1.0, 0.0, 1.0], &[1.0, 0.0, 1.0], 2).is_err());
    }
}
