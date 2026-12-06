// SPDX-License-Identifier: Apache-2.0
//! The FP32 mode's layer glue (area `nf32`, lane RF-E4): what the FP16 encoder pass takes from
//! the Whisper project (`wenc_add_layernorm`, `wgelu_erf`, decision FD-1), over FP32 rows.
//!
//! GLiNER-PII's DeBERTa backbone runs in FP32 on the device by default: at FP16 storage its span
//! probabilities miss the plan's 2e-3 bound against gliner's FP32 model (lane RF-E4), and FP32
//! products (cuBLAS with FP32 operands and compute) plus these kernels and the FP32 entries of
//! `nembed` and `nattn` keep every activation in FP32, as PyTorch's FP32 model does.
//!
//! - [`nf32_add_layernorm`]: `x = x + dx`, then `dx = LayerNorm(x) · w + b`, the residual and
//!   post-LN step of every layer: the arithmetic of `wenc_add_layernorm` (FP32 statistics in two
//!   passes, CUDA's `rsqrtf`) with no rounding.
//! - [`nf32_gelu_erf`]: `nn.GELU()` (`approximate="none"`) in place, PyTorch's CUDA expression
//!   `x · 0.5 · (1 + erf(x · M_SQRT1_2))` with libdevice's `erff`, as `wgelu_erf`.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use crate::common::{MAX_WARPS, block_sum, rsqrt};

unsafe extern "C" {
    /// libdevice's single-precision error function, CUDA's `erff`.
    fn __nv_erff(x: f32) -> f32;
}

/// `x = x + dx`, then `dx = layernorm(x) · w + b`, over FP32 rows of `d`.
///
/// One block per row, a multiple of 32 threads (the launcher uses 128).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nf32_add_layernorm(
    mut x: DisjointSlice<f32>,
    mut dx: DisjointSlice<f32>,
    w: &[f32],
    b: &[f32],
    d: u32,
    eps: f32,
) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's reduction scratch, used by `block_sum` alone.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let d = d as usize;
    let row = thread::blockIdx_x() as usize * d;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    // SAFETY: the launcher checks both buffers hold whole rows; rows are disjoint across blocks.
    let (xr, dr) = unsafe { (x.as_mut_ptr().add(row), dx.as_mut_ptr().add(row)) };
    let mut sum = 0.0f32;
    let mut i = tid;
    while i < d {
        // SAFETY: element `i` of this row belongs to this thread.
        unsafe {
            let v = *xr.add(i) + *dr.add(i);
            *xr.add(i) = v;
            sum += v;
        }
        i += threads;
    }
    // SAFETY: every thread of the block calls it; `scratch` is the block's.
    let mean = unsafe { block_sum(sum, scratch) } / d as f32;
    let mut var = 0.0f32;
    let mut i = tid;
    while i < d {
        // SAFETY: this thread wrote element `i` above.
        let c = unsafe { *xr.add(i) } - mean;
        var += c * c;
        i += threads;
    }
    // SAFETY: as above.
    let rstd = rsqrt(unsafe { block_sum(var, scratch) } / d as f32 + eps);
    let mut i = tid;
    while i < d {
        // SAFETY: this thread's element of `x` (written above) and of `dx` (already read).
        unsafe { *dr.add(i) = (*xr.add(i) - mean) * rstd * w[i] + b[i] };
        i += threads;
    }
}

/// Exact-erf GELU in place over FP32 values; one thread per value, any 1-D grid covering
/// `x.len()` threads.
#[kernel]
pub fn nf32_gelu_erf(mut x: DisjointSlice<f32>) {
    if let Some(v) = x.get_mut(thread::index_1d()) {
        // SAFETY: `__nv_erff` is a pure libdevice function defined for every `f32`.
        let erf = unsafe { __nv_erff(*v * core::f32::consts::FRAC_1_SQRT_2) };
        *v = *v * 0.5 * (1.0 + erf);
    }
}
