//! Masked self-attention on the CPU backend: per head, `softmax(Q Kᵀ · scale) V` as two
//! products on strided views of the fused `[seq][3d]` projection, one task per `(row, head)` on
//! the pool.
//!
//! Every query position is computed, padding included, as the oracle and `transformers` do;
//! keys at positions `>= len` are not multiplied at all, which is what the additive mask comes
//! to after the softmax. The softmax is the oracle's (`f64` inside), so the two paths differ
//! only in the products.

use ot_cpu::CpuError;
use ot_cpu::gemm::{Beta, Mat, MatMut, gemm_nn, gemm_nt};

use super::Cpu;
use crate::error::EncoderError;
use crate::reference::ops::softmax_inplace;

impl Cpu {
    /// The attention of `lens.len()` rows: `qkv: [rows][seq][3d]` in, `[rows][seq][d]` out, row
    /// `r` keeping its first `lens[r]` keys.
    pub(crate) fn attention(
        &self,
        qkv: &[f32],
        seq: usize,
        lens: &[usize],
        (d, heads): (usize, usize),
    ) -> Result<Vec<f32>, EncoderError> {
        let heads = heads.max(1);
        let (rows, hd) = (lens.len(), d / heads);
        let row_len = seq * 3 * d;
        if qkv.len() != rows * row_len || hd * heads != d {
            return Err(EncoderError::Shape(format!(
                "attention over {rows} rows of {seq} x {}: {} values, {heads} heads of {hd}",
                3 * d,
                qkv.len()
            )));
        }
        let parts = self.compute().collect(rows * heads, |i| {
            let (r, h) = (i / heads, i % heads);
            head(
                &qkv[r * row_len..(r + 1) * row_len],
                (seq, lens[r]),
                (d, hd, h),
            )
        })?;
        let mut out = vec![0.0f32; rows * seq * d];
        for (i, part) in parts.iter().enumerate() {
            let (r, h) = (i / heads, i % heads);
            for t in 0..seq {
                let at = (r * seq + t) * d + h * hd;
                out[at..at + hd].copy_from_slice(&part[t * hd..(t + 1) * hd]);
            }
        }
        Ok(out)
    }
}

/// Head `h` of one row: `[seq][hd]`.
fn head(
    qkv: &[f32],
    (seq, len): (usize, usize),
    (d, hd, h): (usize, usize, usize),
) -> Result<Vec<f32>, CpuError> {
    let len = len.min(seq);
    let mut out = vec![0.0f32; seq * hd];
    if len == 0 {
        return Ok(out);
    }
    let scale = (hd as f32).powf(-0.5);
    let q = Mat::new(&qkv[h * hd..], seq, hd, 3 * d);
    let k = Mat::new(&qkv[d + h * hd..], len, hd, 3 * d);
    let v = Mat::new(&qkv[2 * d + h * hd..], len, hd, 3 * d);
    let mut scores = vec![0.0f32; seq * len];
    gemm_nt(q, k, MatMut::dense(&mut scores, seq, len), Beta::Overwrite)?;
    for row in scores.chunks_exact_mut(len) {
        row.iter_mut().for_each(|s| *s *= scale);
        softmax_inplace(row);
    }
    gemm_nn(
        Mat::dense(&scores, seq, len),
        v,
        MatMut::dense(&mut out, seq, hd),
        Beta::Overwrite,
    )?;
    Ok(out)
}
