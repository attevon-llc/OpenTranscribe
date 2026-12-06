//! The DTW of word timing: CTranslate2 4.8.4's `negative_dtw` (`src/dtw.cc`), the cheapest
//! monotone path through the negated alignment matrix, run on the host as CTranslate2 runs it
//! (`compute_alignments` moves the matrix to the CPU first, `src/models/whisper.cc:404-406`).
//!
//! The recurrence and its tie rule are CTranslate2's, which ports `openai/whisper`'s
//! `timing.py` `dtw_cpu`: the diagonal only when it is strictly the cheapest, then up when it is
//! strictly the cheapest, else left (`src/dtw.cc:52-67`). CTranslate2's backtrace forces the
//! first row left and the first column up (`src/dtw.cc:9-36`); on a finite matrix the path never
//! reaches either before `(0, 0)`, so those moves are not needed here.

/// Why [`negative_dtw`] refused a matrix.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum DtwError {
    /// The matrix does not hold `rows × frames` values.
    #[error("alignment matrix of {len} values for {rows} × {frames}")]
    Shape {
        /// Values given.
        len: usize,
        /// Rows asked for.
        rows: usize,
        /// Frames asked for.
        frames: usize,
    },
    /// A value is NaN or infinite. CTranslate2 would walk such a matrix to a path through row
    /// or frame -1; here the window fails instead.
    #[error("alignment matrix value {index} is not finite")]
    NonFinite {
        /// The first such value.
        index: usize,
    },
}

/// Trace codes of the recurrence.
const DIAGONAL: u8 = 0;
const UP: u8 = 1;
const LEFT: u8 = 2;

/// The path through `x`, a row-major `[rows][frames]` matrix, as `(row, frame)` pairs from
/// `(0, 0)` to `(rows - 1, frames - 1)`; empty when either side is 0.
///
/// # Errors
///
/// [`DtwError`] for a matrix of the wrong length or with a value that is not finite.
pub fn negative_dtw(x: &[f32], rows: usize, frames: usize) -> Result<Vec<(u32, u32)>, DtwError> {
    if x.len() != rows * frames {
        return Err(DtwError::Shape {
            len: x.len(),
            rows,
            frames,
        });
    }
    if let Some(index) = x.iter().position(|v| !v.is_finite()) {
        return Err(DtwError::NonFinite { index });
    }
    if rows == 0 || frames == 0 {
        return Ok(Vec::new());
    }
    let (n, m) = (rows, frames);
    let w = m + 1;
    let mut cost = vec![f32::INFINITY; (n + 1) * w];
    let mut trace = vec![LEFT; (n + 1) * w];
    cost[0] = 0.0;
    for j in 1..=m {
        for i in 1..=n {
            let (c0, c1, c2) = (
                cost[(i - 1) * w + j - 1],
                cost[(i - 1) * w + j],
                cost[i * w + j - 1],
            );
            let (c, t) = if c0 < c1 && c0 < c2 {
                (c0, DIAGONAL)
            } else if c1 < c0 && c1 < c2 {
                (c1, UP)
            } else {
                (c2, LEFT)
            };
            cost[i * w + j] = -x[(i - 1) * m + (j - 1)] + c;
            trace[i * w + j] = t;
        }
    }
    let (mut i, mut j) = (n, m);
    let mut path = Vec::with_capacity(n + m);
    // Every value is finite, so the first row is reached only at (1, 1) by a diagonal (its other
    // cells cost infinity and the first column too): `i` and `j` reach 0 together.
    while i > 0 && j > 0 {
        path.push((index(i - 1), index(j - 1)));
        match trace[i * w + j] {
            DIAGONAL => (i, j) = (i - 1, j - 1),
            UP => i -= 1,
            _ => j -= 1,
        }
    }
    path.reverse();
    Ok(path)
}

/// A row or frame index as a pair element; both are bounded by the context (448) and the
/// encoder positions (1,500).
fn index(value: usize) -> u32 {
    u32::try_from(value).unwrap_or(u32::MAX)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_token_per_frame_pair_follows_the_diagonal() {
        // 3 rows × 6 frames, row i attends to frames 2i and 2i + 1.
        let (n, m) = (3, 6);
        let x: Vec<f32> = (0..n * m)
            .map(|k| if (k % m) / 2 == k / m { 1.0 } else { -1.0 })
            .collect();
        assert_eq!(
            negative_dtw(&x, n, m).unwrap(),
            [(0, 0), (0, 1), (1, 2), (1, 3), (2, 4), (2, 5)]
        );
    }

    #[test]
    fn ties_go_left_unless_the_diagonal_or_up_is_strictly_cheaper() {
        // A flat matrix ties everywhere: the path goes left along the last row, then up the
        // first frame.
        assert_eq!(
            negative_dtw(&[0.0; 6], 2, 3).unwrap(),
            [(0, 0), (1, 0), (1, 1), (1, 2)]
        );
    }

    #[test]
    fn a_wrong_length_or_a_nan_is_refused_and_an_empty_side_aligns_nothing() {
        assert!(matches!(
            negative_dtw(&[0.0; 5], 2, 3),
            Err(DtwError::Shape { len: 5, .. })
        ));
        assert_eq!(
            negative_dtw(&[0.0, f32::NAN], 1, 2),
            Err(DtwError::NonFinite { index: 1 })
        );
        assert_eq!(negative_dtw(&[], 4, 0).unwrap(), []);
    }
}
