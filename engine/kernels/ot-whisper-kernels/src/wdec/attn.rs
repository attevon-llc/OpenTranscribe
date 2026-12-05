// SPDX-License-Identifier: Apache-2.0
//! The body of [`super::wdec_self_attn`]: one row and one head per block of
//! [`super::ATTN_THREADS`] threads.
//!
//! mimizuku `self_attn` (`whisper.cu:321-366` at `0a0aced`) line by line, with the keys and
//! values of position `j` read from the slot of row `hist[row][j]` of the lane cache
//! `[layers][lane_rows][positions][d]` instead of a per-sequence cache: each warp takes every `warps`-th position and reduces its
//! 64-wide product with a butterfly, the block takes the softmax, and two halves of the block
//! each sum every other position before one adds the other's partial.

use cuda_device::{DisjointSlice, thread, warp};

use super::HEAD_DIM;
use crate::common::{block_max, block_sum, f16_of, f32_of, pair_of, round_f16};

/// The block's shared arrays: the scaled query `[64]`, the scores `[MAX_POSITIONS]`, the second
/// half's partial output `[64]` and a reduction scratch `[MAX_WARPS]`.
pub(super) struct Shared {
    pub(super) q: *mut f32,
    pub(super) scores: *mut f32,
    pub(super) red: *mut f32,
    pub(super) scratch: *mut f32,
}

/// What one block computes.
pub(super) struct SelfCall {
    pub(super) row: usize,
    pub(super) pos: usize,
    pub(super) d: usize,
    pub(super) positions: usize,
    pub(super) lane_rows: usize,
    pub(super) layer: usize,
}

impl SelfCall {
    /// Element offset of head `head`'s columns at position `j` in the slot of the row the
    /// history table names, or `None` when it names a row outside the lane.
    #[inline(always)]
    fn slot(&self, hist: &[i32], j: usize, head: usize) -> Option<usize> {
        let src = hist[self.row * self.positions + j];
        if src < 0 || src as usize >= self.lane_rows {
            return None;
        }
        let row = src as usize;
        Some(((self.layer * self.lane_rows + row) * self.positions + j) * self.d + head * HEAD_DIM)
    }
}

/// The attention of `call.row` at `call.pos` for head `blockIdx.y` into `out`.
///
/// # Safety
///
/// Every thread of a block of [`super::ATTN_THREADS`] threads calls it; `pos < MAX_POSITIONS`;
/// the buffers hold the shapes of [`super::wdec_self_attn`]; `shared` points at the block's own
/// arrays of the sizes [`Shared`] names.
#[inline(always)]
pub(super) unsafe fn self_attention(
    qkv: &[u16],
    (hist, kc, vc): (&[i32], &[u32], &[u16]),
    out: &mut DisjointSlice<u16>,
    call: &SelfCall,
    shared: &Shared,
) {
    let head = thread::blockIdx_y() as usize;
    let tid = thread::threadIdx_x() as usize;
    let (w, lane) = (tid / 32, warp::lane_id() as usize);
    let warps = thread::blockDim_x() as usize / 32;
    let len = call.pos + 1;
    if tid < HEAD_DIM {
        let q = f32_of(qkv[call.row * 3 * call.d + head * HEAD_DIM + tid]);
        // SAFETY: `tid < 64`, inside the query array.
        unsafe { *shared.q.add(tid) = round_f16(q * 0.125) };
    }
    thread::sync_threads();

    let mut j = w;
    while j < len {
        let slot = call.slot(hist, j, head);
        let (k0, k1) = slot.map_or((f32::NAN, f32::NAN), |at| pair_of(kc[at / 2 + lane]));
        // SAFETY: `2 · lane + 1 < 64`; the query was written before the barrier.
        let mut a = unsafe { *shared.q.add(2 * lane) * k0 + *shared.q.add(2 * lane + 1) * k1 };
        let mut offset = 16u32;
        while offset > 0 {
            a += warp::shuffle_xor_f32(a, offset);
            offset >>= 1;
        }
        if lane == 0 {
            // SAFETY: `j < len <= MAX_POSITIONS`; position `j` is this warp's alone.
            unsafe { *shared.scores.add(j) = round_f16(a) };
        }
        j += warps;
    }
    thread::sync_threads();

    let threads = thread::blockDim_x() as usize;
    let mut m = f32::NEG_INFINITY;
    let mut j = tid;
    while j < len {
        // SAFETY: `j < len`, written before the barrier.
        m = m.max(unsafe { *shared.scores.add(j) });
        j += threads;
    }
    // SAFETY: the whole block reaches the reductions; the scratch is the block's.
    let m = unsafe { block_max(m, shared.scratch) };
    let mut s = 0.0f32;
    let mut j = tid;
    while j < len {
        // SAFETY: as above.
        s += (unsafe { *shared.scores.add(j) } - m).exp();
        j += threads;
    }
    // SAFETY: as above.
    let s = unsafe { block_sum(s, shared.scratch) };
    let mut j = tid;
    while j < len {
        // SAFETY: position `j` is this thread's alone in this loop.
        unsafe {
            let p = shared.scores.add(j);
            *p = round_f16((*p - m).exp() / s);
        }
        j += threads;
    }
    thread::sync_threads();

    let (c, half) = (tid % HEAD_DIM, tid / HEAD_DIM);
    let mut a = 0.0f32;
    let mut j = half;
    while j < len {
        let v = call
            .slot(hist, j, head)
            .map_or(f32::NAN, |at| f32_of(vc[at + c]));
        // SAFETY: `j < len`, the probabilities were written before the barrier.
        a += unsafe { *shared.scores.add(j) } * v;
        j += 2;
    }
    if half == 1 {
        // SAFETY: `c < 64`.
        unsafe { *shared.red.add(c) = a };
    }
    thread::sync_threads();
    if half == 0 {
        // SAFETY: `c < 64`, written by the second half before the barrier; column `c` of this
        // head and row is this thread's alone, and the launcher checks `out` holds the rows.
        unsafe {
            *out.get_unchecked_mut(call.row * call.d + head * HEAD_DIM + c) =
                f16_of(a + *shared.red.add(c));
        }
    }
}
