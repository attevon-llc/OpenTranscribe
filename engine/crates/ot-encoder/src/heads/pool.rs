//! sentence-transformers pooling, `Dense` and `Normalize`.
//!
//! `Pooling._forward_padded` (`sentence_transformer/modules/pooling.py`): `mean` is the sum of
//! the valid tokens over `max(count, 1e-9)`; `cls` is the first valid token (index 0 under right
//! padding); `max` is the element-wise maximum over the valid tokens. `Dense`:
//! `activation(linear(x))` (`base/modules/dense.py`). `Normalize`: `F.normalize(x, p=2, dim=1)`,
//! that is `x / max(‖x‖₂, 1e-12)`.

use crate::head::{DenseActivation, DenseLayer, Pooling};
use crate::reference::ops::{linear, tanh};

/// One vector per row, `[rows][d]`, from the hidden state `[rows][seq][d]`.
#[must_use]
pub(crate) fn pool(
    hidden: &[f32],
    lengths: &[usize],
    seq: usize,
    d: usize,
    mode: Pooling,
) -> Vec<f32> {
    let mut out = Vec::with_capacity(lengths.len() * d);
    for (r, &len) in lengths.iter().enumerate() {
        let row = &hidden[r * seq * d..(r + 1) * seq * d];
        let valid = &row[..len.min(seq) * d];
        match mode {
            Pooling::Cls => out.extend_from_slice(&row[..d]),
            Pooling::Mean => {
                let count = (len as f64).max(1e-9);
                for c in 0..d {
                    let sum: f64 = valid.chunks_exact(d).map(|t| f64::from(t[c])).sum();
                    out.push((sum / count) as f32);
                }
            }
            Pooling::Max => {
                for c in 0..d {
                    let max = valid
                        .chunks_exact(d)
                        .map(|t| t[c])
                        .fold(f32::NEG_INFINITY, f32::max);
                    out.push(max);
                }
            }
        }
    }
    out
}

/// One `Dense` layer over `[rows][in]`.
#[must_use]
pub(crate) fn dense(x: &[f32], layer: &DenseLayer, w: &[f32], b: Option<&[f32]>) -> Vec<f32> {
    let mut y = linear(x, layer.in_features, w, b);
    if layer.activation == DenseActivation::Tanh {
        y.iter_mut().for_each(|v| *v = tanh(*v));
    }
    y
}

/// L2-normalises every row of `width` in place.
pub(crate) fn normalize(x: &mut [f32], width: usize) {
    for row in x.chunks_exact_mut(width.max(1)) {
        let norm = row
            .iter()
            .map(|v| f64::from(*v).powi(2))
            .sum::<f64>()
            .sqrt();
        let scale = 1.0 / norm.max(1e-12);
        row.iter_mut()
            .for_each(|v| *v = (f64::from(*v) * scale) as f32);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mean_pool_ignores_padding() {
        // one row, seq 3, d 1, len 2: the padded 100 must not count
        assert_eq!(
            pool(&[1.0, 3.0, 100.0], &[2], 3, 1, Pooling::Mean),
            vec![2.0]
        );
        assert_eq!(
            pool(&[1.0, 3.0, 100.0], &[2], 3, 1, Pooling::Max),
            vec![3.0]
        );
    }

    #[test]
    fn normalize_gives_unit_rows() {
        let mut x = vec![3.0, 4.0, 0.0, 0.0];
        normalize(&mut x, 2);
        assert_eq!(x, vec![0.6, 0.8, 0.0, 0.0]);
    }
}
