// SPDX-License-Identifier: Apache-2.0
//! The cross-attention kernels of a decoder step (kernel inventory rows 14-16): scores and
//! chunk statistics, probabilities times values per chunk, and the sum of the chunks. One block
//! per 64-frame chunk, head and group reads the chunk's K or V once for the group's rows, as
//! 16-byte loads all in flight before the first is used; the bodies are in `super::cross`.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use super::{CHUNK, HEAD_DIM, MAX_WIDTH, cross, live};
use crate::common::f16_of;

/// Cross-attention scores of each live row of a group against one 64-frame chunk of its
/// window's keys, one head per block: `S[r][head][j] = round(round(q / 8) · k_j)`, and the
/// chunk's `(max, Σ exp(S - max))` in `stat[r][head][chunk]`. The chunk's keys are read once for
/// the group's `width <= MAX_WIDTH` rows.
///
/// `q` `[rows][d]` FP16; `xslot` `[groups]`; `xkv` `[slots][layers][2][heads][frames][64]` as
/// words; `scores` `[rows][heads][frames]` and `stat` `[rows][heads][chunks][2]` FP32. Grid
/// `(chunks, d / 64, rows / width)`, [`super::ATTN_THREADS`] threads. A slot outside `0..slots` gives
/// NaN scores, and so does an `xkv` that is not 16-byte aligned or a whole number of 16-byte
/// quads, which the launcher refuses. M `cross_scores` (`whisper.cu:368`), widened to a group.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_cross_scores(
    q: &[u16],
    pos: &[i32],
    flags: &[u32],
    xslot: &[i32],
    xkv: &[u32],
    mut scores: DisjointSlice<f32>,
    mut stat: DisjointSlice<f32>,
    d: u32,
    frames: u32,
    width: u32,
    slots: u32,
    layers: u32,
    layer: u32,
    positions: u32,
) {
    static mut KEYS: SharedArray<u32, { cross::KEY_WORDS }> = SharedArray::UNINIT;
    static mut QUERY: SharedArray<f32, { MAX_WIDTH * HEAD_DIM }> = SharedArray::UNINIT;
    static mut CHUNK_SCORES: SharedArray<f32, { MAX_WIDTH * CHUNK }> = SharedArray::UNINIT;
    let (group, width) = (thread::blockIdx_z() as usize, width as usize);
    let (live, capture, at) = cross::group_rows(flags, pos, (group, width), positions as usize);
    if live == 0 {
        return;
    }
    let call = cross::Call {
        group,
        width,
        live,
        capture,
        pos: at,
        chunk: thread::blockIdx_x() as usize,
        head: thread::blockIdx_y() as usize,
        slot: xslot[group],
        d: d as usize,
        frames: frames as usize,
        slots: slots as usize,
        layers: layers as usize,
        layer: layer as usize,
    };
    // SAFETY: raw pointers to the block's shared arrays, used between `cross::scores`' barriers.
    let shared = unsafe {
        cross::ScoreShared {
            keys: SharedArray::as_raw_mut_ptr(&raw mut KEYS),
            query: SharedArray::as_raw_mut_ptr(&raw mut QUERY),
            chunk: SharedArray::as_raw_mut_ptr(&raw mut CHUNK_SCORES),
        }
    };
    // SAFETY: the launcher checks every buffer against the shape and a block of
    // `ATTN_THREADS` threads; the whole block reaches this call.
    unsafe { cross::scores(q, xkv, &mut scores, &mut stat, &call, &shared) };
}

/// The probabilities of one chunk from every chunk's statistics, `p = round(exp(S - m) / Σ)`,
/// and their weighted sum of the chunk's values into `part[r][head][chunk]` `[64]` FP32, for each
/// live row of a group, the chunk's values read once for the group. When a
/// row has `CAPTURE`, `capture_stride` divides `r`, `a = r / capture_stride < capture_rows` and
/// `aslot[layer · heads + head] = k >= 0`, the probabilities also go to row
/// `(a · positions + pos[r]) · capture_heads + k` of `align`, rows of `align_pitch` FP16 values.
/// A stride of 1 captures every row (an alignment pass); a stride of `width`, each group's first
/// row (a lane's decode capture, one capture row per group).
///
/// Buffers as `wdec_cross_scores`; `aslot` `[layers · heads]` (empty for no capture), `align`
/// `[capture_rows][positions][capture_heads][align_pitch]`. Grid `(chunks, d / 64, rows / width)`,
/// [`super::ATTN_THREADS`] threads. M `cross_pv` (`whisper.cu:407`), widened to a group.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_cross_pv(
    scores: &[f32],
    stat: &[f32],
    pos: &[i32],
    flags: &[u32],
    xslot: &[i32],
    xkv: &[u32],
    aslot: &[i32],
    mut part: DisjointSlice<f32>,
    mut align: DisjointSlice<u16>,
    d: u32,
    frames: u32,
    width: u32,
    slots: u32,
    layers: u32,
    layer: u32,
    positions: u32,
    capture_rows: u32,
    capture_stride: u32,
    capture_heads: u32,
    align_pitch: u32,
) {
    static mut VALUES: SharedArray<u32, { cross::VALUE_WORDS }> = SharedArray::UNINIT;
    static mut PROBS: SharedArray<f32, { MAX_WIDTH * CHUNK }> = SharedArray::UNINIT;
    static mut RED: SharedArray<f32, { cross::RED_LEN }> = SharedArray::UNINIT;
    static mut STATS: SharedArray<f32, { 2 * MAX_WIDTH }> = SharedArray::UNINIT;
    let (group, width) = (thread::blockIdx_z() as usize, width as usize);
    let (live, capture, at) = cross::group_rows(flags, pos, (group, width), positions as usize);
    if live == 0 {
        return;
    }
    let call = cross::Call {
        group,
        width,
        live,
        capture,
        pos: at,
        chunk: thread::blockIdx_x() as usize,
        head: thread::blockIdx_y() as usize,
        slot: xslot[group],
        d: d as usize,
        frames: frames as usize,
        slots: slots as usize,
        layers: layers as usize,
        layer: layer as usize,
    };
    let capture = cross::Capture {
        positions: positions as usize,
        rows: capture_rows as usize,
        stride: capture_stride as usize,
        heads: capture_heads as usize,
        pitch: align_pitch as usize,
    };
    // SAFETY: raw pointers to the block's shared arrays, used between `cross::pv`'s barriers.
    let shared = unsafe {
        cross::PvShared {
            values: SharedArray::as_raw_mut_ptr(&raw mut VALUES),
            probs: SharedArray::as_raw_mut_ptr(&raw mut PROBS),
            red: SharedArray::as_raw_mut_ptr(&raw mut RED),
            stats: SharedArray::as_raw_mut_ptr(&raw mut STATS),
        }
    };
    // SAFETY: the launcher checks every buffer against the shape and a block of
    // `ATTN_THREADS` threads; the whole block reaches this call.
    unsafe {
        cross::pv(
            scores, stat, xkv, aslot, &mut part, &mut align, &call, &capture, &shared,
        )
    };
}

/// The sum of each live row's chunk outputs, rounded once: `out[r][head] = round(Σ_chunk
/// part[r][head][chunk])`.
///
/// `part` `[rows][heads][chunks][64]` FP32, `out` `[rows][d]` FP16. Grid `(d / 64, rows)`, 64
/// threads. M `cross_combine` (`whisper.cu:443`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_cross_combine(
    part: &[f32],
    pos: &[i32],
    flags: &[u32],
    mut out: DisjointSlice<u16>,
    d: u32,
    chunks: u32,
    positions: u32,
) {
    let (head, row) = (thread::blockIdx_x() as usize, thread::blockIdx_y() as usize);
    if live(flags, pos, row, positions as usize).is_none() {
        return;
    }
    let (d, chunks, c) = (d as usize, chunks as usize, thread::threadIdx_x() as usize);
    let heads = d / HEAD_DIM;
    let base = (row * heads + head) * chunks * HEAD_DIM + c;
    let mut sum = 0.0f32;
    let mut k = 0;
    while k < chunks {
        sum += part[base + k * HEAD_DIM];
        k += 1;
    }
    // SAFETY: column `c` of head `head` of `row` is this thread's alone; the launcher checks
    // `out` holds `rows` rows of `d` and launches 64 threads.
    unsafe { *out.get_unchecked_mut(row * d + head * HEAD_DIM + c) = f16_of(sum) };
}
