// SPDX-License-Identifier: Apache-2.0
//! Decoder step kernels: embedding, KV write, self-attention, cross-attention and position
//! advance (WN plan section 2.4, rows 11-16 and 18), on the lane device state of plan section 5.0.
//!
//! # The step
//!
//! A step runs over the first `rows` rows of the lane (the span's groups times `W`). Row `r` is
//! **live** when its `flags` have `ACTIVE` and not `DONE` and `0 <= pos[r] < positions`; every
//! kernel skips the other rows, as mimizuku skips `done` ones. A live row feeds `tok[r][pos[r]]`
//! at position `pos[r]` and its logits choose the token at `pos[r] + 1`. Everything that changes
//! between steps is read from device memory (WN-3), so one captured graph replays every step.
//! For each decoder layer `l` the caller runs, around its own GEMMs and layer norms:
//!
//! 1. [`wdec_embed`] (before layer 0): `x[r] = tok_emb[tok[r][p]] + pos_emb[p]`;
//! 2. [`wdec_kv_write`]: the layer's K and V of row `r` into `kc`/`vc` slot `(l, r, p)`;
//! 3. [`wdec_self_attn`]: causal single-query attention over positions `0..=p`;
//! 4. [`wdec_cross_scores`], [`wdec_cross_pv`], [`wdec_cross_combine`]: attention over the
//!    window's 1,500 encoder frames, read from its K/V slot `xslot[r / W]` once per group of
//!    `W` rows (WN-4);
//!
//! and after the search kernels have written `tok[r][p + 1]`, [`wdec_advance`]: `pos[r] += 1`
//! for every row still live. Search kernels never move `pos`; a row they activate takes the
//! position its group decided at.
//!
//! # Layouts
//!
//! FP16 travels as `u16` bits, or as `u32` words of two values where a kernel walks pairs. `tok`
//! and `hist` are `[lane_rows][positions]`, `kc`/`vc` `[layers][lane_rows][positions][d]`,
//! activations `[rows][d]` (QKV `[rows][3d]`), the cross K/V slots `[slot][layer][k|v][head]
//! [frames][64]` (`ot_whisper::xkv`). Heads are 64 wide in every Whisper model.
//!
//! # Rounding (WN-2)
//!
//! Storage is FP16, arithmetic FP32, and a kernel rounds where PyTorch's FP16 decoder does: the
//! embedding sum, the scaled query, the attention scores and probabilities, and the attention
//! output. The host references are `ot_whisper::reference::dec`.
//!
//! Ported from mimizuku `kernels/whisper.cu:304-453, 495` at `0a0aced` (`embed`, `kv_write`,
//! `self_attn`, `cross_scores`, `cross_pv`, `cross_combine`, `advance`), with the position read
//! per row instead of from one batch counter (plan F5), so rows at different positions share a
//! step.

mod attn;
mod cross;

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use crate::common::{MAX_WARPS, f16_of, pair_of, word_of};

/// Head width of every Whisper model.
pub const HEAD_DIM: usize = 64;

/// Most decoder positions of any Whisper model (`max_target_positions`), the size of
/// [`wdec_self_attn`]'s score buffer.
pub const MAX_POSITIONS: usize = 448;

/// Encoder frames per cross-attention chunk: one block of [`wdec_cross_scores`] and
/// [`wdec_cross_pv`] per chunk, mimizuku's `XCH`.
pub const CHUNK: usize = 64;

/// Most rows a group has (beam width or sampled rows, at most 8): the queries
/// [`wdec_cross_scores`] holds in shared memory.
pub const MAX_WIDTH: usize = 8;

/// Threads per block of [`wdec_self_attn`], [`wdec_cross_scores`] and [`wdec_cross_pv`].
pub const ATTN_THREADS: usize = 128;

/// Bits of a row's `flags` word; equal to `ot_whisper::lane::state::flag`.
pub mod flag {
    /// The row holds a hypothesis.
    pub const ACTIVE: u32 = 0x1;
    /// The row has finished; step kernels skip it.
    pub const DONE: u32 = 0x2;
    /// [`super::wdec_cross_pv`] writes the row's alignment-head probabilities.
    pub const CAPTURE: u32 = 0x4;
}

/// Two FP16 NaNs: what a row reads when its state names a token or a row outside the lane, so
/// the fault reaches its logits instead of an out-of-bounds read.
const NAN_WORD: u32 = 0x7e00_7e00;

/// The position of `row` when it is live (`ACTIVE`, not `DONE`, `0 <= pos < positions`).
#[inline(always)]
fn live(flags: &[u32], pos: &[i32], row: usize, positions: usize) -> Option<usize> {
    let (f, p) = (flags[row], pos[row]);
    if f & flag::ACTIVE != 0 && f & flag::DONE == 0 && p >= 0 && (p as usize) < positions {
        Some(p as usize)
    } else {
        None
    }
}

/// `x[r] = round(tok_emb[tok[r][p]] + pos_emb[p])` for every live row `r`, zero for the others.
///
/// `tok` `[lane_rows][positions]`, `pos` and `flags` `[lane_rows]`, the token embedding `emb`
/// `[vocab][d]` and the learned positions `pos_emb` `[positions][d]` as words, `x` `[rows][d]` as
/// words (`d` even). One block per row of `x`, any multiple of 32 threads. A token outside the
/// vocabulary gives NaNs. M `embed` (`whisper.cu:306`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_embed(
    tok: &[i32],
    pos: &[i32],
    flags: &[u32],
    emb: &[u32],
    pos_emb: &[u32],
    mut x: DisjointSlice<u32>,
    d: u32,
    positions: u32,
    vocab: u32,
) {
    let (half_d, positions) = (d as usize / 2, positions as usize);
    let row = thread::blockIdx_x() as usize;
    let token = live(flags, pos, row, positions).map(|p| (p, tok[row * positions + p]));
    let mut c = thread::threadIdx_x() as usize;
    while c < half_d {
        let word = match token {
            Some((p, t)) if t >= 0 && (t as u32) < vocab => {
                let (e0, e1) = pair_of(emb[t as usize * half_d + c]);
                let (p0, p1) = pair_of(pos_emb[p * half_d + c]);
                word_of(e0 + p0, e1 + p1)
            }
            Some(_) => NAN_WORD,
            None => 0,
        };
        // SAFETY: one block per row and `c < d / 2`, so the word is this thread's alone; the
        // launcher checks `x` holds `rows` rows of `d`.
        unsafe { *x.get_unchecked_mut(row * half_d + c) = word };
        c += thread::blockDim_x() as usize;
    }
}

/// The K and V of each live row's current position into the self-attention cache: words
/// `[d, 3d)` and `[2d, 3d)` of `qkv[r]` to `kc`/`vc` slot `(layer, r, pos[r])`; at layer 0 also
/// `hist[r][pos[r]] = r`, the row holding its own newest position (WN-6).
///
/// `qkv` `[rows][3d]`, `kc`/`vc` `[layers][lane_rows][positions][d]`, as words; `hist`
/// `[lane_rows][positions]`. One block per row, any multiple of 32 threads. M `kv_write`
/// (`whisper.cu:312`), with the slot written once, at the step that made it.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_kv_write(
    qkv: &[u32],
    pos: &[i32],
    flags: &[u32],
    mut kc: DisjointSlice<u32>,
    mut vc: DisjointSlice<u32>,
    mut hist: DisjointSlice<i32>,
    d: u32,
    positions: u32,
    lane_rows: u32,
    layer: u32,
) {
    let (half_d, positions) = (d as usize / 2, positions as usize);
    let row = thread::blockIdx_x() as usize;
    let Some(p) = live(flags, pos, row, positions) else {
        return;
    };
    if layer == 0 && thread::threadIdx_x() == 0 {
        // SAFETY: entry `(row, p)` is this block's row alone; the launcher checks `hist` holds
        // `lane_rows · positions` entries.
        unsafe { *hist.get_unchecked_mut(row * positions + p) = row as i32 };
    }
    let dst = ((layer as usize * lane_rows as usize + row) * positions + p) * half_d;
    let src = row * 3 * half_d;
    let mut c = thread::threadIdx_x() as usize;
    while c < half_d {
        // SAFETY: slot `(layer, row, p)` belongs to this block's row alone and `c < d / 2`; the
        // launcher checks both caches hold `layers · lane_rows · positions` rows of `d`.
        unsafe {
            *kc.get_unchecked_mut(dst + c) = qkv[src + half_d + c];
            *vc.get_unchecked_mut(dst + c) = qkv[src + 2 * half_d + c];
        }
        c += thread::blockDim_x() as usize;
    }
}

/// Causal single-query self-attention of each live row over its positions `0..=pos[r]`, one
/// head per block: `out[r][head] = round(Σ_j p_j v_j)` with `p = round(softmax(round(round(q /
/// 8) · k_j)))`, where position `j`'s key and value are read from the slot of row `hist[r][j]`
/// (WN-6), so beams share prefixes without cache copies. An entry outside the lane gives NaNs.
///
/// `qkv` `[rows][3d]` as FP16, `hist` `[lane_rows][positions]`, `kc`
/// `[layers][lane_rows][positions][d]` as words, `vc` the same as FP16, `out` `[rows][d]` FP16. Grid `(rows, d / 64)`, [`ATTN_THREADS`] threads;
/// `positions <= MAX_POSITIONS`. M `self_attn` (`whisper.cu:321`).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wdec_self_attn(
    qkv: &[u16],
    pos: &[i32],
    flags: &[u32],
    hist: &[i32],
    kc: &[u32],
    vc: &[u16],
    mut out: DisjointSlice<u16>,
    d: u32,
    positions: u32,
    lane_rows: u32,
    layer: u32,
) {
    static mut Q: SharedArray<f32, HEAD_DIM> = SharedArray::UNINIT;
    static mut SCORES: SharedArray<f32, MAX_POSITIONS> = SharedArray::UNINIT;
    static mut RED: SharedArray<f32, HEAD_DIM> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    let row = thread::blockIdx_x() as usize;
    let Some(p) = live(flags, pos, row, positions as usize) else {
        return;
    };
    // SAFETY: raw pointers to the block's shared arrays, used only by this block's threads
    // between the barriers of `attn::self_attention`.
    let shared = unsafe {
        attn::Shared {
            q: SharedArray::as_raw_mut_ptr(&raw mut Q),
            scores: SharedArray::as_raw_mut_ptr(&raw mut SCORES),
            red: SharedArray::as_raw_mut_ptr(&raw mut RED),
            scratch: SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        }
    };
    let call = attn::SelfCall {
        row,
        pos: p,
        d: d as usize,
        positions: positions as usize,
        lane_rows: lane_rows as usize,
        layer: layer as usize,
    };
    // SAFETY: the launcher checks every buffer against the shape, `positions <= MAX_POSITIONS`
    // and a block of `ATTN_THREADS` threads; the whole block reaches this call.
    unsafe { attn::self_attention(qkv, (hist, kc, vc), &mut out, &call, &shared) };
}

/// Cross-attention scores of each live row of a group against one 64-frame chunk of its
/// window's keys, one head per block: `S[r][head][j] = round(round(q / 8) · k_j)`, and the
/// chunk's `(max, Σ exp(S - max))` in `stat[r][head][chunk]`. The chunk's keys are read once for
/// the group's `width <= MAX_WIDTH` rows (WN-4).
///
/// `q` `[rows][d]` FP16; `xslot` `[groups]`; `xkv` `[slots][layers][2][heads][frames][64]` as
/// words; `scores` `[rows][heads][frames]` and `stat` `[rows][heads][chunks][2]` FP32. Grid
/// `(chunks, d / 64, rows / width)`, [`ATTN_THREADS`] threads. A slot outside `0..slots` gives
/// NaN scores. M `cross_scores` (`whisper.cu:368`), widened to a group.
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
/// live row of a group, the chunk's values read once for the group (WN-4). When a
/// row has `CAPTURE`, `r < replay_rows` and `aslot[layer · heads + head] = k >= 0`, the
/// probabilities also go to row `(r · positions + pos[r]) · capture_heads + k` of `align`, rows
/// of `align_pitch` FP16 values.
///
/// Buffers as [`wdec_cross_scores`]; `aslot` `[layers · heads]` (empty for no capture), `align`
/// `[replay_rows][positions][capture_heads][align_pitch]`. Grid `(chunks, d / 64, rows / width)`,
/// [`ATTN_THREADS`] threads. M `cross_pv` (`whisper.cu:407`), widened to a group.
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
    replay_rows: u32,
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
        replay_rows: replay_rows as usize,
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

/// `pos[r] += 1` for every live row `r < pos.len()`, after the search kernels; and thread 0
/// counts the step in `step[0]`.
///
/// One thread per row, any 1-D grid that covers `pos.len()`. A row that reaches `positions`
/// stops being live; the host's check fails it alone. M `advance` (`whisper.cu:495`), per row.
#[kernel]
pub fn wdec_advance(
    mut pos: DisjointSlice<i32>,
    flags: &[u32],
    mut step: DisjointSlice<u32>,
    positions: u32,
) {
    let i = thread::index_1d();
    let row = i.get();
    if row == 0 {
        // SAFETY: the launcher checks `step` holds one counter; only thread 0 touches it.
        unsafe { *step.get_unchecked_mut(0) += 1 };
    }
    if let Some(p) = pos.get_mut(i) {
        let f = flags[row];
        if f & flag::ACTIVE != 0 && f & flag::DONE == 0 && *p >= 0 && (*p as u32) < positions {
            *p += 1;
        }
    }
}
