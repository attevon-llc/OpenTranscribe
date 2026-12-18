//! The encoder self-attention on a card without the fused kernel (the sm_75 tier: Turing, the
//! T4): the documented library route, `softmax((q / 8) kᵀ) v` per window and head as two
//! cuBLASLt FP16 products with FP32 accumulation around a row softmax (`wenc_softmax_rows`).
//! scriptrs runs its encoder attention the same way on cards its fused kernel does not serve
//! (`src/cuda/encoder/attention.rs`, `UnfusedAttention`: cuBLAS score and value products, a
//! softmax kernel between them).
//!
//! Per window `w` and head `h`, over the fused QKV `[batch · frames, 3d]`:
//!
//! 1. `scores = (1/8) · Q_h · K_hᵀ`, `[frames, frames]` FP32: `Q_h` and `K_h` are strided views of
//!    the QKV (row stride `3d`, the head's 64 columns), K read transposed;
//! 2. `probs = softmax(scores)` per row, rounded to FP16 once, as the fused kernel rounds its
//!    probabilities before `P · V`;
//! 3. `out[w, :, h] = probs · V_h`, FP16, written into the head's 64 columns of the merged context
//!    (row stride `d`).
//!
//! Each product's shape is the same for every batch (one window, one head), so its one cuBLASLt
//! algorithm per product key ([`super::invariant`], site [`super::rows::Site::Attention`]) holds at every
//! batch: a window's attention does not depend on its neighbours (contract BI-1). cudakit 0.3's
//! `Matmul` has no batch count, so the heads run one after another; the scratch is one head's.
//! It agrees with the fused kernel to accumulation order, not bit for bit; both agree with
//! [`crate::reference::attn::plain`].

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, CudaView, CudaViewMut};
use cudakit::{Gpu, Matmul, MatmulPlan, Operands, Output, Scale, element_count};

use super::DeviceError;
use crate::kernels::attn::HEAD_DIM;
use crate::kernels::enc::EncoderGlue;
use crate::reference::attn::EncAttention;

/// Where the products' plans come from: the model's plans at [`super::rows::Site::Attention`]
/// (one algorithm per product key), or cuBLASLt's heuristic for a kernel leg.
pub(crate) type Planner<'a> = &'a dyn Fn(Matmul) -> Result<Arc<MatmulPlan>, cudakit::Error>;

/// The softmax scale, `1 / sqrt(64)`.
const SCALE: f32 = 0.125;

/// One head's scores and probabilities.
#[derive(Debug)]
pub(crate) struct UnfusedAttention {
    frames: usize,
    scores: CudaSlice<f32>,
    probs: CudaSlice<u16>,
}

impl UnfusedAttention {
    /// Device bytes of the scratch for windows of `frames` encoder positions.
    #[must_use]
    pub(crate) fn bytes(frames: usize) -> u64 {
        (frames * frames * (4 + 2)) as u64
    }

    /// The scratch for windows of `frames` encoder positions on `stream`.
    ///
    /// # Errors
    ///
    /// cudakit's `DimensionOverflow`; the driver's error when an allocation fails.
    pub(crate) fn new(stream: &Arc<CudaStream>, frames: usize) -> Result<Self, DeviceError> {
        let len = element_count("attention scores", &[frames, frames])?;
        Ok(Self {
            frames,
            scores: stream.alloc_zeros(len)?,
            probs: stream.alloc_zeros(len)?,
        })
    }

    /// The attention of `qkv` (`[batch · frames, 3d]` FP16) into `out` (`[batch · frames, d]`
    /// FP16), queued on `gpu`'s stream, with `glue`'s softmax and `plan`'s products.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when `d` is not a multiple of 64, the frames are not the
    /// scratch's or a buffer does not match the shape; cudakit's error when a plan or a launch
    /// fails.
    pub(crate) fn run(
        &mut self,
        (gpu, glue, plan): (&Gpu, &EncoderGlue, Planner<'_>),
        qkv: &CudaView<'_, u16>,
        out: &mut CudaViewMut<'_, u16>,
        shape: EncAttention,
    ) -> Result<(), DeviceError> {
        let EncAttention { batch, frames, d } = shape;
        if d == 0 || !d.is_multiple_of(HEAD_DIM) || frames != self.frames {
            return Err(DeviceError::Shape(format!(
                "unfused attention of width {d} over {frames} frames (scratch for {})",
                self.frames
            )));
        }
        if qkv.len() != batch * frames * 3 * d || out.len() != batch * frames * d {
            return Err(DeviceError::Shape(format!(
                "unfused attention buffers of {} and {} for {batch} windows",
                qkv.len(),
                out.len()
            )));
        }
        let scores_spec = Matmul::new(frames, frames, HEAD_DIM, Operands::F16)
            .transposed(false, true)
            .with_strides(Some(3 * d), Some(3 * d), None)
            .with_output(Output::F32);
        let values_spec = Matmul::new(frames, HEAD_DIM, frames, Operands::F16)
            .with_strides(None, Some(3 * d), Some(d))
            .with_output(Output::F16);
        let scores_plan = plan(scores_spec)?;
        let values_plan = plan(values_spec)?;
        // A strided operand spans `(rows - 1) · stride + 64` values from its first.
        let strided = |stride: usize| (frames - 1) * stride + HEAD_DIM;
        for w in 0..batch {
            let window = w * frames * 3 * d;
            for h in 0..d / HEAD_DIM {
                let column = h * HEAD_DIM;
                let q_at = window + column;
                let k_at = window + d + column;
                let v_at = window + 2 * d + column;
                let q = qkv.slice(q_at..q_at + strided(3 * d));
                let k = qkv.slice(k_at..k_at + strided(3 * d));
                let v = qkv.slice(v_at..v_at + strided(3 * d));
                gpu.matmul(
                    &scores_plan,
                    Scale::new(SCALE, 0.0),
                    &q,
                    &k,
                    &mut self.scores,
                )?;
                glue.softmax_rows(
                    gpu.stream(),
                    &self.scores.as_view(),
                    &mut self.probs.as_view_mut(),
                    frames,
                )?;
                let o_at = w * frames * d + column;
                let mut o = out.slice_mut(o_at..o_at + strided(d));
                gpu.matmul(&values_plan, Scale::OVERWRITE, &self.probs, &v, &mut o)?;
            }
        }
        Ok(())
    }
}
