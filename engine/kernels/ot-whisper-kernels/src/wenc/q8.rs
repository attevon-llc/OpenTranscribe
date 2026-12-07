// SPDX-License-Identifier: Apache-2.0
//! The two passes around the encoder's INT8 products (W8A8, quantization plan
//! `docs/design/v080_quantization_plan.md` sections 5.2 and 5.7), in the `wenc` area because
//! they are encoder glue around the cuBLASLt GEMMs (`wenc` already links libdevice).
//!
//! cuBLASLt's INT8 product takes INT8 operands into an INT32 output with no epilogue (cuBLAS 13.5
//! docs, `cublasLtMatmul()` Table 1; plan section 5.2.1), so the activations are quantized here
//! before it and the INT32 sums turned back into FP16 here after it.
//!
//! Every floating-point step is one libdevice `_rn` operation (round to nearest even, never
//! contracted into a fused multiply-add), in the order of the host mirror
//! `ot_whisper::quant`, so the kernel leg compares the two for equality. A row's maximum
//! magnitude is a max-reduction, which is exact in any order, so the result does not depend on
//! the block size or on which other rows share the launch: a row quantizes the same alone or in
//! a batch of eight windows (OD-1).
//!
//! New (no upstream port); the rule is CTranslate2's symmetric per-row INT8.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use crate::common::{MAX_WARPS, block_max, pair_of, word_of};

unsafe extern "C" {
    /// `a · b`, rounded to nearest even (CUDA's `__fmul_rn`).
    fn __nv_fmul_rn(a: f32, b: f32) -> f32;
    /// `a + b`, rounded to nearest even (CUDA's `__fadd_rn`).
    fn __nv_fadd_rn(a: f32, b: f32) -> f32;
    /// `a / b`, IEEE division rounded to nearest even (CUDA's `__fdiv_rn`).
    fn __nv_fdiv_rn(a: f32, b: f32) -> f32;
    /// `x` to the nearest integer, ties to even (CUDA's `__float2int_rn`); NaN gives 0.
    fn __nv_float2int_rn(x: f32) -> i32;
    /// `x` to the nearest `f32`, ties to even (CUDA's `__int2float_rn`).
    fn __nv_int2float_rn(x: i32) -> f32;
}

/// The largest INT8 magnitude produced (`ot_whisper::quant::Q_MAX`).
const Q_MAX: f32 = 127.0;

/// One value quantized with the row's `inv = 127 / absmax`, as its byte.
#[inline(always)]
fn q8(x: f32, inv: f32) -> u32 {
    // SAFETY: pure libdevice functions defined for every input.
    let q = unsafe { __nv_float2int_rn(__nv_fmul_rn(x, inv)) };
    (q.clamp(-127, 127) as i8 as u8) as u32
}

/// Quantizes each row of FP16 activations to INT8 with a scale per row:
/// `scale[r] = absmax / 127`, `q = clamp(rint(x · (127 / absmax)), -127, 127)`; a row of zeros
/// gives `scale = 0` and `q = 0`.
///
/// `x` is `[rows, cols]` FP16 as words, `q` is `[rows, cols]` INT8 as words of four, `scale` is
/// `[rows]`; `cols` is a multiple of 4. One block per row, a multiple of 32 threads (the launcher
/// uses 128); each thread takes groups of four values.
#[kernel]
pub fn wenc_q8_rows(
    x: &[u32],
    mut q: DisjointSlice<u32>,
    mut scale: DisjointSlice<f32>,
    cols: u32,
) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's shared array; only `block_max` touches it.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let groups = cols as usize / 4;
    let row = thread::blockIdx_x() as usize;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    // SAFETY: the launcher checks `x` holds `rows · cols / 2` words and `q` `rows · cols / 4`;
    // rows are disjoint across blocks.
    let (xr, qr) = unsafe {
        (
            x.as_ptr().add(row * 2 * groups),
            q.as_mut_ptr().add(row * groups),
        )
    };
    let mut absmax = 0.0f32;
    let mut g = tid;
    while g < groups {
        // SAFETY: `g < groups`, inside the row.
        let (a, b) = pair_of(unsafe { *xr.add(2 * g) });
        let (c, d) = pair_of(unsafe { *xr.add(2 * g + 1) });
        absmax = absmax.max(a.abs()).max(b.abs()).max(c.abs()).max(d.abs());
        g += threads;
    }
    // SAFETY: every thread of the block reaches this call; `scratch` is the block's.
    let absmax = unsafe { block_max(absmax, scratch) };
    // SAFETY: pure libdevice function.
    let inv = unsafe { __nv_fdiv_rn(Q_MAX, absmax) };
    let mut g = tid;
    while g < groups {
        let word = if absmax == 0.0 {
            0
        } else {
            // SAFETY: as above.
            let (a, b) = pair_of(unsafe { *xr.add(2 * g) });
            let (c, d) = pair_of(unsafe { *xr.add(2 * g + 1) });
            q8(a, inv) | q8(b, inv) << 8 | q8(c, inv) << 16 | q8(d, inv) << 24
        };
        // SAFETY: word `g` of this row belongs to this thread.
        unsafe { *qr.add(g) = word };
        g += threads;
    }
    if tid == 0 {
        // SAFETY: pure libdevice function; `row` is inside `scale` (launcher's check).
        unsafe {
            *scale.as_mut_ptr().add(row) = if absmax == 0.0 {
                0.0
            } else {
                __nv_fdiv_rn(absmax, Q_MAX)
            };
        }
    }
}

/// The INT32 sums of an INT8 product back to FP16 with the bias:
/// `y[r][c] = f16(f32(acc[r][c]) · sx[r] · sw[c] + b[c])`, each step rounded to nearest even and
/// FP16 rounding once at the end (as the FP16 path's β = 1 product rounds its accumulator once).
///
/// `acc` is `[rows, n]`, `sx` `[rows]`, `sw` `[n]`, `b` `[n]` FP16 as words, `y` `[rows, n]` FP16
/// as words; `n` even. One thread per word of `y`, any 1-D grid that covers `rows · n / 2`.
#[kernel]
pub fn wenc_q8_dequant(
    acc: &[i32],
    sx: &[f32],
    sw: &[f32],
    b: &[u32],
    mut y: DisjointSlice<u32>,
    rows: u32,
    n: u32,
) {
    let n2 = n as usize / 2;
    let i = thread::index_1d().get();
    if i < rows as usize * n2 {
        let (r, c2) = (i / n2, i % n2);
        let (b0, b1) = pair_of(b[c2]);
        let s = sx[r];
        let value = |k: usize, bias: f32| {
            // SAFETY: pure libdevice functions.
            unsafe {
                __nv_fadd_rn(
                    __nv_fmul_rn(
                        __nv_fmul_rn(__nv_int2float_rn(acc[2 * i + k]), s),
                        sw[2 * c2 + k],
                    ),
                    bias,
                )
            }
        };
        // SAFETY: the launcher checks `y` holds `rows · n / 2` words; each thread writes its own.
        unsafe { *y.as_mut_ptr().add(i) = word_of(value(0, b0), value(1, b1)) };
    }
}
