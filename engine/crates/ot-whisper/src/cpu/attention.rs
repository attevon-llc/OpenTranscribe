//! Multi-head attention on the CPU: per head, `softmax(s · q kᵀ) v` with both products on
//! `ot_cpu::gemm` (`gemm_nt` for the scores, `gemm_nn` for the values), the reference's
//! [`crate::reference::ops::Attention`] graph. A head reads its columns of the (often fused)
//! projections in place: a strided view whose leading dimension is the projection's row width.

use ot_cpu::gemm::{Beta, Mat, MatMut, gemm_nn, gemm_nt};
use ot_cpu::{Compute, CpuError};

use super::ops::scaled_softmax;

/// `rows` rows of a row-major matrix whose rows start `ld` values apart: queries, keys or values
/// of every head, `d` columns from the start of `data`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Operand<'a> {
    data: &'a [f32],
    rows: usize,
    ld: usize,
}

impl<'a> Operand<'a> {
    /// `rows` rows of `data`, `ld` values apart.
    pub(crate) fn new(data: &'a [f32], rows: usize, ld: usize) -> Self {
        Self { data, rows, ld }
    }

    /// Columns `start..start + width` as a view (no copy); a view past the slice is refused by
    /// the product.
    fn columns(&self, start: usize, width: usize) -> Mat<'a> {
        Mat::new(
            self.data.get(start..).unwrap_or_default(),
            self.rows,
            width,
            self.ld,
        )
    }
}

/// One attention call: queries against keys and values, every one `d` columns wide, without a
/// mask (a decoder row attends to exactly the keys it is given).
#[derive(Debug, Clone, Copy)]
pub(crate) struct Attention<'a> {
    /// Queries, already projected.
    pub(crate) q: Operand<'a>,
    /// Keys.
    pub(crate) k: Operand<'a>,
    /// Values.
    pub(crate) v: Operand<'a>,
    /// Width of a query, key and value.
    pub(crate) d: usize,
    /// Head count.
    pub(crate) heads: usize,
}

/// What a call returns.
#[derive(Debug, Default)]
pub(crate) struct Attended {
    /// `[q_rows][d]`.
    pub(crate) out: Vec<f32>,
    /// `[heads][q_rows][k_rows]` when asked for, empty otherwise.
    pub(crate) probs: Vec<f32>,
}

impl Attention<'_> {
    /// Runs every head: across `pool` when one is given, else on the calling thread (inside a
    /// pass that is itself spread across the pool). With `keep_probs` the probabilities are
    /// returned.
    ///
    /// # Errors
    ///
    /// [`CpuError::Shape`] for operands that disagree.
    pub(crate) fn run(
        &self,
        keep_probs: bool,
        pool: Option<&Compute>,
    ) -> Result<Attended, CpuError> {
        let (q_rows, k_rows, d) = (self.q.rows, self.k.rows, self.d);
        let heads = self.heads.max(1);
        let hd = d / heads;
        if hd * heads != d || self.v.rows != k_rows {
            return Err(CpuError::Shape(format!(
                "{d} columns in {heads} heads, {k_rows} keys and {} values",
                self.v.rows
            )));
        }
        let scale = (hd as f32).powf(-0.5);
        let head = |h: usize| -> Result<(Vec<f32>, Vec<f32>), CpuError> {
            let cols = h * hd;
            let mut scores = vec![0.0f32; q_rows * k_rows];
            gemm_nt(
                self.q.columns(cols, hd),
                self.k.columns(cols, hd),
                MatMut::dense(&mut scores, q_rows, k_rows),
                Beta::Overwrite,
            )?;
            if k_rows > 0 {
                scores
                    .chunks_exact_mut(k_rows)
                    .for_each(|row| scaled_softmax(row, scale));
            }
            let mut out = vec![0.0f32; q_rows * hd];
            gemm_nn(
                Mat::dense(&scores, q_rows, k_rows),
                self.v.columns(cols, hd),
                MatMut::dense(&mut out, q_rows, hd),
                Beta::Overwrite,
            )?;
            Ok((out, if keep_probs { scores } else { Vec::new() }))
        };
        let per_head = match pool {
            Some(compute) => compute.collect(heads, head)?,
            None => (0..heads).map(head).collect::<Result<Vec<_>, _>>()?,
        };
        let mut attended = Attended {
            out: vec![0.0f32; q_rows * d],
            probs: Vec::with_capacity(if keep_probs {
                heads * q_rows * k_rows
            } else {
                0
            }),
        };
        for (h, (out, probs)) in per_head.into_iter().enumerate() {
            for (dst, src) in attended.out.chunks_exact_mut(d).zip(out.chunks_exact(hd)) {
                dst[h * hd..(h + 1) * hd].copy_from_slice(src);
            }
            attended.probs.extend_from_slice(&probs);
        }
        Ok(attended)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::reference::ops;

    fn values(n: usize, s: f32) -> Vec<f32> {
        (0..n).map(|i| ((i as f32 + s) * 0.113).sin()).collect()
    }

    #[test]
    fn attention_matches_the_reference_with_probabilities() -> Result<(), CpuError> {
        let (q_rows, k_rows, d, heads) = (3, 37, 128, 2);
        let (q, k, v) = (
            values(q_rows * d, 1.0),
            values(k_rows * d, 2.0),
            values(k_rows * d, 3.0),
        );
        let mut want_probs = Vec::new();
        let want = ops::Attention {
            q: &q,
            k: &k,
            v: &v,
            d,
            heads,
        }
        .run(Some(&mut want_probs));
        let compute = Compute::new(2)?;
        for pool in [None, Some(&compute)] {
            let got = Attention {
                q: Operand::new(&q, q_rows, d),
                k: Operand::new(&k, k_rows, d),
                v: Operand::new(&v, k_rows, d),
                d,
                heads,
            }
            .run(true, pool)?;
            for (g, w) in got.out.iter().zip(&want) {
                assert!((g - w).abs() < 1e-5, "{g} vs {w}");
            }
            assert_eq!(got.probs.len(), want_probs.len());
            for (g, w) in got.probs.iter().zip(&want_probs) {
                assert!((g - w).abs() < 1e-6, "{g} vs {w}");
            }
        }
        Ok(())
    }

    #[test]
    fn a_head_reads_its_columns_of_a_fused_projection() -> Result<(), CpuError> {
        // q, k and v as thirds of one `[rows][3d]` buffer give what three dense buffers give.
        let (rows, d, heads) = (5, 64, 4);
        let fused = values(rows * 3 * d, 4.0);
        let part = |third: usize| -> Vec<f32> {
            fused
                .chunks_exact(3 * d)
                .flat_map(|r| r[third * d..(third + 1) * d].iter().copied())
                .collect()
        };
        let (q, k, v) = (part(0), part(1), part(2));
        let dense = Attention {
            q: Operand::new(&q, rows, d),
            k: Operand::new(&k, rows, d),
            v: Operand::new(&v, rows, d),
            d,
            heads,
        }
        .run(false, None)?;
        let strided = Attention {
            q: Operand::new(&fused, rows, 3 * d),
            k: Operand::new(&fused[d..], rows, 3 * d),
            v: Operand::new(&fused[2 * d..], rows, 3 * d),
            d,
            heads,
        }
        .run(false, None)?;
        assert_eq!(dense.out, strided.out);
        Ok(())
    }
}
