// SPDX-License-Identifier: Apache-2.0
//! Encoder glue around the cuBLASLt GEMMs (kernel inventory rows 1, 2, 4-7 and 9), and the row
//! softmax of the unfused encoder attention a Turing card runs (`wenc_softmax_rows`).
//!
//! Ported from mimizuku `kernels/whisper.cu` at `0a0aced` (lines cited per kernel), with two
//! layout changes the runtime fixes (`ot_whisper::layout`): the convolutions' im2col is
//! **tap-major**, `X[row][k · c_in + c]`, matching the exported conv weights `w[o][k · c_in + c]`
//! (mimizuku writes `c · 3 + k` against PyTorch's own `[o][c][k]`); and the cross K/V of a batch
//! of windows is packed into per-window slots by `wenc_xkv_pack` instead of mimizuku's batched
//! GEMM into a head-contiguous buffer (plan F6).
//!
//! FP16 tensors travel as `u16` bits; most kernels walk packed pairs as `u32` words, so their
//! row widths are even and their buffers 4-byte aligned (the launchers check the widths).
//! Activations are row-major `[batch · positions, width]`; log-mel is `[batch, n_mels, frames]`.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

/// The INT8 activation quantize and dequantize around the W8A8 encoder products (QZ-W).
pub mod q8;

use crate::common::{MAX_WARPS, block_max, block_sum, f16_of, pair_of, word_of};

unsafe extern "C" {
    /// libdevice's reciprocal square root, CUDA's `rsqrtf` (`rsqrt.approx.f32`), which mimizuku's
    /// and PyTorch's layer norms call. Reached as a declared libdevice symbol because cuda-oxide's
    /// own `rsqrt_approx_f32` intrinsic is catalogued sm_80+ (`scalar_math.rs`, `v1:i0802`).
    fn __nv_rsqrtf(x: f32) -> f32;
}

/// conv1's GEMM operand (kernel 3, padding 1), tap-major: `x[(g, t)][k · n_mels + c] =
/// mel[g][c][t + k - 1]`, zero outside the window.
///
/// `mel` is `[batch, n_mels, frames]`, `x` is `[batch · frames, 3 · n_mels]`; one thread per
/// element of `x`, any 1-D grid that covers `x.len()`. M `im2col1` (`whisper.cu:122`).
#[kernel]
pub fn wenc_im2col1(mel: &[u16], mut x: DisjointSlice<u16>, n_mels: u32, frames: u32) {
    let (n_mels, frames) = (n_mels as usize, frames as usize);
    let i = thread::index_1d().get();
    if let Some(slot) = x.get_mut(thread::index_1d()) {
        let width = 3 * n_mels;
        let (row, j) = (i / width, i % width);
        let (g, t) = (row / frames, row % frames);
        let (k, c) = (j / n_mels, j % n_mels);
        // `t + k - 1` in [0, frames): tap 0 of frame 0 and tap 2 of the last frame are padding.
        *slot = if t + k >= 1 && t + k - 1 < frames {
            mel[(g * n_mels + c) * frames + t + k - 1]
        } else {
            0
        };
    }
}

/// conv2's GEMM operand (kernel 3, stride 2, padding 1), tap-major: `x[(g, t)][k · d + c] =
/// h1[(g, 2t + k - 1)][c]`, zero outside the window.
///
/// `h1` is conv1's output `[batch · frames, d]`, `x` is `[batch · positions, 3d]` with
/// `positions = ceil(frames / 2)`, both as `u32` words (`d` even). One thread per word of `x`:
/// each tap is a contiguous run of `d` channels, so reads and writes are coalesced. M `im2col2`
/// (`whisper.cu:132`).
#[kernel]
pub fn wenc_im2col2(h1: &[u32], mut x: DisjointSlice<u32>, d: u32, frames: u32) {
    let (half_d, frames) = (d as usize / 2, frames as usize);
    let positions = frames.div_ceil(2);
    let i = thread::index_1d().get();
    if let Some(slot) = x.get_mut(thread::index_1d()) {
        let width = 3 * half_d;
        let (row, j) = (i / width, i % width);
        let (g, t) = (row / positions, row % positions);
        let (k, c) = (j / half_d, j % half_d);
        *slot = if 2 * t + k >= 1 && 2 * t + k - 1 < frames {
            h1[(g * frames + 2 * t + k - 1) * half_d + c]
        } else {
            0
        };
    }
}

/// `x[r][c] = round(x[r][c] + pos[r mod period][c])`: the sinusoidal positions after conv2.
///
/// `x` is `[rows, d]` and `pos` at least `[period, d]`, as words (`d` even); one thread per word.
/// M `add_pos` (`whisper.cu:116`).
#[kernel]
pub fn wenc_add_pos(mut x: DisjointSlice<u32>, pos: &[u32], d: u32, period: u32) {
    let (half_d, period) = (d as usize / 2, period as usize);
    let i = thread::index_1d().get();
    if let Some(word) = x.get_mut(thread::index_1d()) {
        let (row, c) = (i / half_d, i % half_d);
        let (a0, a1) = pair_of(*word);
        let (p0, p1) = pair_of(pos[(row % period) * half_d + c]);
        *word = word_of(a0 + p0, a1 + p1);
    }
}

/// Layer norm of one row of `n2` FP16 pairs at `x`, written to `y`: FP32 mean and biased
/// variance (two passes over memory), CUDA's `rsqrtf` through libdevice, then
/// `(v - mean) · rstd · w + b` rounded once. mimizuku's `ln_row` (`whisper.cu:50-64`).
///
/// # Safety
///
/// Every thread of the block calls it (it reduces over the block); `x` and `y` hold `n2` words,
/// `w` and `b` hold `n2` words; a thread writes only the words it reads (`tid + n · threads`).
#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "inlined into two kernels; a struct would only rename the same seven values"
)]
unsafe fn ln_row(
    x: *const u32,
    w: &[u32],
    b: &[u32],
    y: *mut u32,
    n2: usize,
    eps: f32,
    scratch: *mut f32,
) {
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let n = (2 * n2) as f32;
    let mut sum = 0.0f32;
    let mut i = tid;
    while i < n2 {
        // SAFETY: `i < n2`, inside the row (caller's contract).
        let (a, c) = pair_of(unsafe { *x.add(i) });
        sum += a + c;
        i += threads;
    }
    // SAFETY: every thread of the block reaches this call; `scratch` is the block's.
    let mean = unsafe { block_sum(sum, scratch) } / n;
    let mut var = 0.0f32;
    let mut i = tid;
    while i < n2 {
        // SAFETY: as above.
        let (a, c) = pair_of(unsafe { *x.add(i) });
        var += (a - mean) * (a - mean) + (c - mean) * (c - mean);
        i += threads;
    }
    // SAFETY: as above.
    let variance = unsafe { block_sum(var, scratch) } / n;
    // SAFETY: `__nv_rsqrtf` is a pure libdevice function defined for every `f32`.
    let rstd = unsafe { __nv_rsqrtf(variance + eps) };
    let mut i = tid;
    while i < n2 {
        // SAFETY: as above; `w` and `b` hold `n2` words.
        let (a, c) = pair_of(unsafe { *x.add(i) });
        let (w0, w1) = pair_of(w[i]);
        let (b0, b1) = pair_of(b[i]);
        // SAFETY: as above; this thread owns word `i` of `y`.
        unsafe { *y.add(i) = word_of((a - mean) * rstd * w0 + b0, (c - mean) * rstd * w1 + b1) };
        i += threads;
    }
}

/// Layer norm over rows of `d` (even): `out = layernorm(x) · w + b`, FP32 statistics, FP16 out.
///
/// One block per row, a multiple of 32 threads (the launcher uses 128), buffers as words.
/// M `layernorm` (`whisper.cu:66`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wenc_layernorm(
    x: &[u32],
    w: &[u32],
    b: &[u32],
    mut out: DisjointSlice<u32>,
    d: u32,
    eps: f32,
) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's shared array; only `block_sum` touches it.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let n2 = d as usize / 2;
    let row = thread::blockIdx_x() as usize * n2;
    // SAFETY: rows are disjoint across blocks; the launcher checks `x`, `out` hold whole rows and
    // `w`, `b` one row; every thread of the block calls `ln_row`.
    unsafe {
        ln_row(
            x.as_ptr().add(row),
            w,
            b,
            out.as_mut_ptr().add(row),
            n2,
            eps,
            scratch,
        )
    };
}

/// The residual add fused with the next layer norm, in place:
/// `x = round(x + dx)`, then `dx = layernorm(x) · w + b`.
///
/// One block per row of `d` (even), a multiple of 32 threads, buffers as words. Each thread
/// reads back only the words it wrote, so the statistics need no barrier after the add.
/// M `add_layernorm` (`whisper.cu:72-81`), with its output always the delta buffer, as every
/// encoder call of mimizuku's `add_ln` passes it.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wenc_add_layernorm(
    mut x: DisjointSlice<u32>,
    mut dx: DisjointSlice<u32>,
    w: &[u32],
    b: &[u32],
    d: u32,
    eps: f32,
) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: as in `wenc_layernorm`.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let n2 = d as usize / 2;
    let row = thread::blockIdx_x() as usize * n2;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    // SAFETY: the launcher checks both buffers hold whole rows; rows are disjoint across blocks.
    let (xr, dr) = unsafe { (x.as_mut_ptr().add(row), dx.as_mut_ptr().add(row)) };
    let mut i = tid;
    while i < n2 {
        // SAFETY: word `i` of this row belongs to this thread.
        unsafe {
            let (a0, a1) = pair_of(*xr.add(i));
            let (d0, d1) = pair_of(*dr.add(i));
            *xr.add(i) = word_of(a0 + d0, a1 + d1);
        }
        i += threads;
    }
    // SAFETY: every thread of the block calls it; each thread reads only the words of `x` it
    // wrote above and overwrites only its own words of `dx`, which it already read.
    unsafe { ln_row(xr, w, b, dr, n2, eps, scratch) };
}

/// Writes `bias` into the first `n` columns of each of `rows` rows of `ld` FP16 values, so a GEMM
/// with β = 1 adds its product to the bias and rounds once, as `torch.addmm` does.
///
/// As words (`n` and `ld` even); one thread per word of the `rows × n / 2` written.
/// M `fill_bias` (`whisper.cu:94`).
#[kernel]
pub fn wenc_fill_bias(mut y: DisjointSlice<u32>, bias: &[u32], rows: u32, n: u32, ld: u32) {
    let (n2, ld2) = (n as usize / 2, ld as usize / 2);
    let i = thread::index_1d().get();
    if i < rows as usize * n2 {
        let (r, c) = (i / n2, i % n2);
        // SAFETY: the launcher checks `y` holds `rows · ld` values and `n <= ld`; each thread
        // writes its own word.
        unsafe { *y.as_mut_ptr().add(r * ld2 + c) = bias[c] };
    }
}

/// Head width of every Whisper model.
pub const HEAD_DIM: usize = 64;

/// Packs one decoder layer's cross K/V GEMM output into the windows' slots:
/// `src[(g, t)][kv · d + h · 64 + e]` goes to
/// `xkv[slot][layer][kv][h][t][e]` with `slot = slots[g]`. A copy, bit for bit.
///
/// `src` is `[windows · frames, 2d]` (K columns, then V), `slots` holds one slot per window (read
/// from device memory), `xkv` is the slot buffer `[slots][layers][2][d / 64][frames][64]`;
/// all FP16 as words. One thread per word of `src`. New; the layout is
/// `ot_whisper::xkv::XkvLayout`.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wenc_xkv_pack(
    src: &[u32],
    slots: &[i32],
    mut xkv: DisjointSlice<u32>,
    d: u32,
    layer: u32,
    layers: u32,
    frames: u32,
) {
    let (d, layer, layers, frames) = (d as usize, layer as usize, layers as usize, frames as usize);
    let i = thread::index_1d().get();
    if i < src.len() {
        let e = 2 * i;
        let (row, col) = (e / (2 * d), e % (2 * d));
        let (g, t) = (row / frames, row % frames);
        let (kv, cc) = (col / d, col % d);
        let (head, k) = (cc / HEAD_DIM, cc % HEAD_DIM);
        // A slot outside the buffer (negative, or past its end) writes nothing: the slot table
        // is device state, and a stale entry must not become a stray write.
        let Ok(slot) = usize::try_from(slots[g]) else {
            return;
        };
        let block = ((slot * layers + layer) * 2 + kv) * (d / HEAD_DIM) + head;
        let at = ((block * frames + t) * HEAD_DIM + k) / 2;
        if at < xkv.len() {
            // SAFETY: `at` is inside `xkv`; distinct source words land on distinct words of a
            // slot, and the launcher checks no two windows of one call share a slot.
            unsafe { *xkv.as_mut_ptr().add(at) = src[i] };
        }
    }
}

/// The row softmax of the unfused encoder attention: `probs[r][c] = exp(s - max) / Σ exp(s -
/// max)` over row `r` of the FP32 `scores` (the scaled `q kᵀ` product), rounded once to FP16 for
/// the `P · V` product, as the fused kernel rounds its probabilities.
///
/// `scores` and `probs` are `rows × cols` (`cols` = encoder frames); one block per row, a
/// multiple of 32 threads (the launcher uses 256). FP32 statistics over the block: the row's
/// maximum, then the sum of exponentials, so every element sees the same two values (a plain
/// softmax, `ot_whisper::reference::attn::plain`, up to the summation order). Sm_75 and newer:
/// shuffles and `exp` only, no tensor-core instruction.
#[kernel]
pub fn wenc_softmax_rows(scores: &[f32], mut probs: DisjointSlice<u16>, cols: u32) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's shared array; only the block reductions touch it.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let cols = cols as usize;
    let row = thread::blockIdx_x() as usize * cols;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let mut m = f32::NEG_INFINITY;
    let mut i = tid;
    while i < cols {
        m = m.max(scores[row + i]);
        i += threads;
    }
    // SAFETY: every thread of the block reaches this call; `scratch` is the block's.
    let m = unsafe { block_max(m, scratch) };
    let mut sum = 0.0f32;
    let mut i = tid;
    while i < cols {
        sum += (scores[row + i] - m).exp();
        i += threads;
    }
    // SAFETY: as above.
    let sum = unsafe { block_sum(sum, scratch) };
    let mut i = tid;
    while i < cols {
        let p = (scores[row + i] - m).exp() / sum;
        // SAFETY: the launcher checks `probs` holds `rows · cols` values; rows are disjoint
        // across blocks and each thread writes the elements it read.
        unsafe { *probs.as_mut_ptr().add(row + i) = f16_of(p) };
        i += threads;
    }
}
