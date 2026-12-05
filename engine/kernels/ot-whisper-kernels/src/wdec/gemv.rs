// SPDX-License-Identifier: Apache-2.0
//! The `wdec_gemv_*` kernels: a skinny GEMM for decode-sized row counts,
//! `y[r][o] = round(x[r] · w[o] + bias[o])` for at most `MR` rows.
//!
//! mimizuku `gemv_body` (`whisper.cu:497-567` at `0a0aced`): each warp owns `COLS` output
//! columns and streams their weight rows once, eight values per lane and pass; `x` is staged in
//! shared memory in chunks of [`CHUNK_WORDS`] words per row and reused by every column of the
//! block; each lane's partial is summed over the warp with a butterfly, and the bias is added in
//! FP32 before the one rounding, as `torch.addmm` does. Decode reads every weight once per step
//! for a handful of rows, so the kernel is bound by weight traffic; whether it beats a tuned
//! cuBLASLt plan at a given row count is LN-H's measurement (plan section 2.4, row 17).

use cuda_device::{DisjointSlice, SharedArray, kernel, thread, warp};
use seq_macro::seq;

use crate::common::{f16_of, f32_of, pair_of};

/// Output columns per warp.
const COLS: usize = 4;

/// Words of `x` (two FP16 values each) staged per row and pass: 1,024 values.
pub const CHUNK_WORDS: usize = 512;

/// Words a lane reads per weight row and pass (eight FP16 values), and per warp.
const LANE_WORDS: usize = 4;
const WARP_WORDS: usize = 32 * LANE_WORDS;

/// The product of at most `MR` rows of `x` `[m][k]` with `w` `[n][k]` into `y` `[m][n]`.
///
/// # Safety
///
/// Every thread of a block of a multiple of 32 threads calls it; `m <= MR`; `k` is a multiple
/// of 8; `x` holds `m · k / 2` words, `w` `n · k / 2`, `y` `m · n` values and `bias` `n` values
/// or none; `xs` points at the block's own `MR · CHUNK_WORDS` shared words.
#[inline(always)]
#[expect(
    clippy::erasing_op,
    clippy::identity_op,
    reason = "`seq!` unrolls the column and word loops with literal indices, so `0 * 8` reads as constant arithmetic"
)]
unsafe fn run<const MR: usize>(
    (x, w, bias): (&[u32], &[u32], &[u16]),
    y: &mut DisjointSlice<u16>,
    (m, n, k): (usize, usize, usize),
    xs: *mut u32,
) {
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let (warp_index, lane) = (tid / 32, warp::lane_id() as usize);
    let n0 = (thread::blockIdx_x() as usize * (threads / 32) + warp_index) * COLS;
    let kw = k / 2;
    let mut acc = [[0.0f32; MR]; COLS];
    let mut k0 = 0;
    while k0 < kw {
        let kc = (kw - k0).min(CHUNK_WORDS);
        // The previous pass has finished reading the staged rows.
        thread::sync_threads();
        let mut i = tid;
        while i < m * kc {
            let (r, j) = (i / kc, i % kc);
            // SAFETY: `r < m <= MR` and `j < CHUNK_WORDS`, inside the staging area.
            unsafe { *xs.add(r * CHUNK_WORDS + j) = x[r * kw + k0 + j] };
            i += threads;
        }
        thread::sync_threads();
        let mut kk = lane * LANE_WORDS;
        while kk < kc {
            let mut wv = [[0.0f32; 8]; COLS];
            seq!(C in 0..4 {
                if n0 + C < n {
                    seq!(T in 0..4 {
                        let (a, b) = pair_of(w[(n0 + C) * kw + k0 + kk + T]);
                        wv[C][2 * T] = a;
                        wv[C][2 * T + 1] = b;
                    });
                }
            });
            let mut r = 0;
            while r < MR {
                if r < m {
                    let mut xf = [0.0f32; 8];
                    seq!(T in 0..4 {
                        // SAFETY: `r < m`, word `kk + T < kc`, written before the barrier.
                        let (a, b) = pair_of(unsafe { *xs.add(r * CHUNK_WORDS + kk + T) });
                        xf[2 * T] = a;
                        xf[2 * T + 1] = b;
                    });
                    seq!(C in 0..4 {
                        seq!(T in 0..8 {
                            acc[C][r] += wv[C][T] * xf[T];
                        });
                    });
                }
                r += 1;
            }
            kk += WARP_WORDS;
        }
        k0 += CHUNK_WORDS;
    }
    seq!(C in 0..4 {
        let mut r = 0;
        while r < MR {
            let mut v = acc[C][r];
            let mut offset = 16u32;
            while offset > 0 {
                v += warp::shuffle_xor_f32(v, offset);
                offset >>= 1;
            }
            if lane == r && r < m && n0 + C < n {
                let b = if bias.is_empty() { 0.0 } else { f32_of(bias[n0 + C]) };
                // SAFETY: element `(r, n0 + C)` is this lane's alone; the launcher checks `y`
                // holds `m · n` values.
                unsafe { *y.get_unchecked_mut(r * n + n0 + C) = f16_of(v + b) };
            }
            r += 1;
        }
    });
}

/// Skinny GEMM for decode-sized row counts: `y[r][o] = round(x[r] · w[o] + bias[o])` for `m <=
/// 1` rows of `x` `[m][k]` and `w` `[n][k]`, both as words, into `y` `[m][n]` FP16; `bias`
/// `[n]` FP16, or empty for none; `k` a multiple of 8. Grid `ceil(n / (4 · warps))` blocks of
/// `32 · warps` threads. M `gemv_1` (`whisper.cu:563`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_gemv_1(
    x: &[u32],
    w: &[u32],
    bias: &[u16],
    mut y: DisjointSlice<u16>,
    m: u32,
    n: u32,
    k: u32,
) {
    static mut XS: SharedArray<u32, { CHUNK_WORDS }> = SharedArray::UNINIT;
    // SAFETY: the launcher checks `m <= 1`, `k` a multiple of 8 and every buffer against the
    // shape; the staging area is the block's own; the whole block calls it.
    unsafe {
        let xs = SharedArray::as_raw_mut_ptr(&raw mut XS);
        run::<1>(
            (x, w, bias),
            &mut y,
            (m as usize, n as usize, k as usize),
            xs,
        );
    }
}

/// Skinny GEMM for decode-sized row counts: `y[r][o] = round(x[r] · w[o] + bias[o])` for `m <=
/// 2` rows of `x` `[m][k]` and `w` `[n][k]`, both as words, into `y` `[m][n]` FP16; `bias`
/// `[n]` FP16, or empty for none; `k` a multiple of 8. Grid `ceil(n / (4 · warps))` blocks of
/// `32 · warps` threads. M `gemv_2` (`whisper.cu:563`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_gemv_2(
    x: &[u32],
    w: &[u32],
    bias: &[u16],
    mut y: DisjointSlice<u16>,
    m: u32,
    n: u32,
    k: u32,
) {
    static mut XS: SharedArray<u32, { 2 * CHUNK_WORDS }> = SharedArray::UNINIT;
    // SAFETY: the launcher checks `m <= 2`, `k` a multiple of 8 and every buffer against the
    // shape; the staging area is the block's own; the whole block calls it.
    unsafe {
        let xs = SharedArray::as_raw_mut_ptr(&raw mut XS);
        run::<2>(
            (x, w, bias),
            &mut y,
            (m as usize, n as usize, k as usize),
            xs,
        );
    }
}

/// Skinny GEMM for decode-sized row counts: `y[r][o] = round(x[r] · w[o] + bias[o])` for `m <=
/// 4` rows of `x` `[m][k]` and `w` `[n][k]`, both as words, into `y` `[m][n]` FP16; `bias`
/// `[n]` FP16, or empty for none; `k` a multiple of 8. Grid `ceil(n / (4 · warps))` blocks of
/// `32 · warps` threads. M `gemv_4` (`whisper.cu:563`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_gemv_4(
    x: &[u32],
    w: &[u32],
    bias: &[u16],
    mut y: DisjointSlice<u16>,
    m: u32,
    n: u32,
    k: u32,
) {
    static mut XS: SharedArray<u32, { 4 * CHUNK_WORDS }> = SharedArray::UNINIT;
    // SAFETY: the launcher checks `m <= 4`, `k` a multiple of 8 and every buffer against the
    // shape; the staging area is the block's own; the whole block calls it.
    unsafe {
        let xs = SharedArray::as_raw_mut_ptr(&raw mut XS);
        run::<4>(
            (x, w, bias),
            &mut y,
            (m as usize, n as usize, k as usize),
            xs,
        );
    }
}

/// Skinny GEMM for decode-sized row counts: `y[r][o] = round(x[r] · w[o] + bias[o])` for `m <=
/// 8` rows of `x` `[m][k]` and `w` `[n][k]`, both as words, into `y` `[m][n]` FP16; `bias`
/// `[n]` FP16, or empty for none; `k` a multiple of 8. Grid `ceil(n / (4 · warps))` blocks of
/// `32 · warps` threads. M `gemv_8` (`whisper.cu:563`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_gemv_8(
    x: &[u32],
    w: &[u32],
    bias: &[u16],
    mut y: DisjointSlice<u16>,
    m: u32,
    n: u32,
    k: u32,
) {
    static mut XS: SharedArray<u32, { 8 * CHUNK_WORDS }> = SharedArray::UNINIT;
    // SAFETY: the launcher checks `m <= 8`, `k` a multiple of 8 and every buffer against the
    // shape; the staging area is the block's own; the whole block calls it.
    unsafe {
        let xs = SharedArray::as_raw_mut_ptr(&raw mut XS);
        run::<8>(
            (x, w, bias),
            &mut y,
            (m as usize, n as usize, k as usize),
            xs,
        );
    }
}
