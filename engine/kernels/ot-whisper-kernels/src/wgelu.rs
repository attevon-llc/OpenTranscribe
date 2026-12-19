// SPDX-License-Identifier: Apache-2.0
//! Exact-erf GELU, `nn.GELU()` with its default `approximate="none"` (kernel inventory row 3).
//!
//! Whisper's encoder applies GELU to both convolutions and to every MLP. cuBLASLt's GELU epilogue
//! is the tanh approximation (plan F7), so the exact one is a kernel.
//!
//! # Why libdevice, and why its own area
//!
//! PyTorch's CUDA kernel computes `x · 0.5 · (1 + erf(x · M_SQRT1_2))` in FP32 and rounds once to
//! FP16, with CUDA's `erff`, which is libdevice's `__nv_erff`. Calling the same function with the
//! same FP32 expression makes this kernel equal PyTorch's table bit for bit, including the
//! negative tail where `1 + erf` cancels and an ulp of `erf` moves the FP16 result; a port of
//! another `erff` (the `libm` crate's, plan option b) differs there. cuda-oxide has no Rust
//! intrinsic for `erf`, but resolves a declared `__nv_` symbol against libdevice (its
//! `extern_libdevice` example and `libdevice_linking.rs:311` at the pinned rev). A libdevice call
//! changes how cuda-oxide links an area (`compiler/lowering-pipeline.md`, "If the lowered module
//! calls CUDA libdevice"), so the GELU lives in its own area and the encoder glue in `wenc` keeps
//! the plain `llc` path whatever happens here.
//!
//! The kernel leg checks it over all 65,536 FP16 inputs against PyTorch's table
//! (`scripts/bench/wn_oracle/oracle_gelu_table.py`). If it fails there, the plan's fallbacks are, in
//! order, (b) a device port of `libm`'s `erff` and (c) a 65,536-entry table built on the host.
//!
//! Ported from mimizuku `kernels/whisper.cu:105-113` (`gelu`, `gelu_inplace`) at `0a0aced`.

use cuda_device::{DisjointSlice, kernel, thread};

use crate::common::{pair_of, word_of};

unsafe extern "C" {
    /// libdevice's single-precision error function, CUDA's `erff`.
    fn __nv_erff(x: f32) -> f32;
}

/// PyTorch's `GeluCUDAKernelImpl` expression for one FP32 value.
#[inline(always)]
fn gelu(x: f32) -> f32 {
    // SAFETY: `__nv_erff` is a pure libdevice function defined for every `f32`.
    let erf = unsafe { __nv_erff(x * core::f32::consts::FRAC_1_SQRT_2) };
    x * 0.5 * (1.0 + erf)
}

/// GELU in place over FP16 values, read and written as packed pairs.
///
/// `x` is the FP16 buffer seen as `u32` words (an even number of values, 4-byte aligned). One
/// thread per word; any 1-D grid that covers `x.len()` threads.
#[kernel]
pub fn wgelu_erf(mut x: DisjointSlice<u32>) {
    if let Some(word) = x.get_mut(thread::index_1d()) {
        let (lo, hi) = pair_of(*word);
        *word = word_of(gelu(lo), gelu(hi));
    }
}
