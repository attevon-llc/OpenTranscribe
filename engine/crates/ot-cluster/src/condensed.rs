//! The condensed distance matrix scipy and `kodama` share, and the one rule that makes a distance.
//!
//! A condensed matrix of `n` observations holds the upper triangle row by row, `n (n - 1) / 2`
//! entries: `(0,1), (0,2) .. (0,n-1), (1,2) ..`
//! (<https://docs.scipy.org/doc/scipy/reference/generated/scipy.spatial.distance.squareform.html>).

use crate::normalise::Normalised;

/// Entries of the condensed matrix of `n` observations, or `None` when the count overflows.
#[must_use]
pub(crate) fn condensed_len(n: usize) -> Option<usize> {
    n.checked_mul(n.saturating_sub(1)).map(|v| v / 2)
}

/// Index of the pair `(i, j)`, `i < j < n`, in the condensed matrix of `n` observations.
#[cfg(test)]
#[must_use]
pub(crate) fn condensed_index(n: usize, i: usize, j: usize) -> usize {
    n * i - i * (i + 1) / 2 + (j - i - 1)
}

/// v0.7.0's distance of two vectors whose cosine is `dot`: the similarity is an f32, the
/// distance is `1 - sim` in f32 clipped to [0, 2] (`np.clip(1.0 - sim, 0.0, 2.0)`).
#[must_use]
pub(crate) fn distance_f32(dot: f64) -> f32 {
    (1.0_f32 - dot as f32).clamp(0.0, 2.0)
}

/// The condensed distance matrix of `members` (kept-row indexes), pair order `(a, b)` with `a`
/// before `b` in `members`.
#[must_use]
pub fn condensed_distances(rows: &Normalised<'_>, members: &[usize]) -> Vec<f32> {
    let n = members.len();
    let mut out = Vec::with_capacity(condensed_len(n).unwrap_or(0));
    for (position, &a) in members.iter().enumerate() {
        for &b in &members[position + 1..] {
            out.push(distance_f32(rows.exact_dot(a, b)));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn length_and_index_at_n_2_and_3() {
        assert_eq!(condensed_len(0), Some(0));
        assert_eq!(condensed_len(1), Some(0));
        assert_eq!(condensed_len(2), Some(1));
        assert_eq!(condensed_len(3), Some(3));
        assert_eq!(condensed_index(2, 0, 1), 0);
        assert_eq!(condensed_index(3, 0, 1), 0);
        assert_eq!(condensed_index(3, 0, 2), 1);
        assert_eq!(condensed_index(3, 1, 2), 2);
    }

    #[test]
    fn index_enumerates_every_slot_once_at_n_7() {
        let n = 7;
        let mut seen = vec![false; condensed_len(n).unwrap_or(0)];
        for i in 0..n {
            for j in i + 1..n {
                let k = condensed_index(n, i, j);
                assert!(!seen[k]);
                seen[k] = true;
            }
        }
        assert!(seen.iter().all(|&s| s));
    }

    #[test]
    fn length_reports_overflow() {
        assert_eq!(condensed_len(usize::MAX), None);
        assert_eq!(
            condensed_len(1 << 20),
            Some((1_usize << 20) * ((1 << 20) - 1) / 2)
        );
    }

    #[test]
    fn distance_is_clipped_to_the_cosine_range() {
        assert_eq!(distance_f32(1.0), 0.0);
        assert_eq!(distance_f32(1.0 + 1e-9), 0.0);
        assert_eq!(distance_f32(-1.0), 2.0);
        assert_eq!(distance_f32(0.75), 0.25);
    }

    #[test]
    fn distances_land_where_the_index_maths_says() {
        let raw = [
            1.0, 0.0, 0.0, //
            0.0, 1.0, 0.0, //
            1.0, 1.0, 0.0, //
            0.0, 0.0, 1.0,
        ];
        let (rows, _) = Normalised::new(&raw, 3, &[0, 1, 2, 3]);
        let d = condensed_distances(&rows, &[0, 1, 2, 3]);
        assert_eq!(d.len(), 6);
        for i in 0..4 {
            for j in i + 1..4 {
                assert_eq!(
                    d[condensed_index(4, i, j)],
                    distance_f32(rows.exact_dot(i, j))
                );
            }
        }
    }
}
