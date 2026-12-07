//! wav2vec2's grouped positional convolution on the CPU backend: im2col per group and frame
//! block, one product against the group's weights, so the 14 GFLOP the oracle's per-element
//! loops cost for a 30 s clip become a handful of GEMMs.

use ot_cpu::gemm::{Beta, Mat, MatMut, gemm_nt};
use ot_nn::reference::conv::GroupedConv;

use super::Cpu;
use crate::error::EncoderError;

/// Output frames one task multiplies: its im2col block is `FRAME_BLOCK * k * cg` values (6 MB for
/// the gender model's 128 taps over 48 channels).
const FRAME_BLOCK: usize = 128;

impl Cpu {
    /// The grouped convolution with its bias, `[batch * frames_out][channels]`, from
    /// `x: [batch * frames_in][channels]` and the tap-major weight `w[o][j * cg + c]`.
    pub(crate) fn grouped_conv(
        &self,
        x: &[f32],
        (w, b): (&[f32], &[f32]),
        shape: GroupedConv,
    ) -> Result<Vec<f32>, EncoderError> {
        let GroupedConv {
            batch,
            channels,
            groups,
            frames_in,
            k,
            pad,
        } = shape;
        let cg = shape.group_channels();
        let frames_out = shape.frames_out();
        if groups == 0
            || cg * groups != channels
            || x.len() != batch * frames_in * channels
            || w.len() != channels * k * cg
            || b.len() != channels
        {
            return Err(EncoderError::Shape(format!(
                "grouped convolution of {batch} x {frames_in} x {channels} with {groups} groups, \
                 kernel {k}: x {}, w {}, b {}",
                x.len(),
                w.len(),
                b.len()
            )));
        }
        let blocks = frames_out.div_ceil(FRAME_BLOCK);
        let parts = self.compute().collect(batch * groups * blocks, |i| {
            let (item, blk) = (i / blocks, i % blocks);
            let (g, grp) = (item / groups, item % groups);
            let frames = blk * FRAME_BLOCK..((blk + 1) * FRAME_BLOCK).min(frames_out);
            let mut cols = vec![0.0f32; frames.len() * k * cg];
            for (row, t) in frames.clone().enumerate() {
                for j in 0..k {
                    let Some(src) = (t + j).checked_sub(pad).filter(|s| *s < frames_in) else {
                        continue;
                    };
                    let from = (g * frames_in + src) * channels + grp * cg;
                    let to = (row * k + j) * cg;
                    cols[to..to + cg].copy_from_slice(&x[from..from + cg]);
                }
            }
            let mut y = vec![0.0f32; frames.len() * cg];
            y.chunks_exact_mut(cg)
                .for_each(|r| r.copy_from_slice(&b[grp * cg..(grp + 1) * cg]));
            gemm_nt(
                Mat::dense(&cols, frames.len(), k * cg),
                Mat::dense(&w[grp * cg * k * cg..(grp + 1) * cg * k * cg], cg, k * cg),
                MatMut::dense(&mut y, frames.len(), cg),
                Beta::Accumulate,
            )?;
            Ok(y)
        })?;
        let mut out = vec![0.0f32; batch * frames_out * channels];
        for (i, part) in parts.iter().enumerate() {
            let (item, blk) = (i / blocks, i % blocks);
            let (g, grp) = (item / groups, item % groups);
            for (row, y) in part.chunks_exact(cg).enumerate() {
                let t = blk * FRAME_BLOCK + row;
                let at = (g * frames_out + t) * channels + grp * cg;
                out[at..at + cg].copy_from_slice(y);
            }
        }
        Ok(out)
    }
}
