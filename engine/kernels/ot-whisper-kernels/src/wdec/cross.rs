// SPDX-License-Identifier: Apache-2.0
//! The bodies of [`super::wdec_cross_scores`] and [`super::wdec_cross_pv`]: one 64-frame chunk
//! of one head per block of [`super::ATTN_THREADS`] threads.
//!
//! mimizuku `cross_scores` and `cross_pv` (`whisper.cu:368-441` at `0a0aced`): FP16 scores and
//! per-chunk `(max, Σ exp)` statistics, then the global softmax from the statistics and the
//! chunk's share of `P · V`. The chunk's keys or values are staged in shared memory first (rows
//! padded to 33 words, so the threads reading one column of 32 rows hit 32 banks) and every dot
//! product reads them from there.

use cuda_device::{DisjointSlice, thread, warp};
use seq_macro::seq;

use super::{CHUNK, HEAD_DIM, flag};
use crate::common::{f16_of, f32_of, pair_of, round_f16};

/// Words of one staged row of 64 FP16 values, padded by one word against bank conflicts.
const ROW_PITCH: usize = HEAD_DIM / 2 + 1;

/// Words of the staged key chunk.
pub(super) const KEY_WORDS: usize = CHUNK * ROW_PITCH;

/// Words of the staged value chunk.
pub(super) const VALUE_WORDS: usize = CHUNK * ROW_PITCH;

/// Frame groups of the `P · V` loop: each takes every 16th frame of the chunk.
const FRAME_GROUPS: usize = 16;

/// Floats of the `P · V` partials, one padded row per frame group.
pub(super) const RED_LEN: usize = FRAME_GROUPS * (HEAD_DIM + 1);

/// One block's place: its row, chunk and head, and the window's K/V slot.
pub(super) struct Call {
    pub(super) row: usize,
    pub(super) chunk: usize,
    pub(super) head: usize,
    pub(super) slot: i32,
    pub(super) d: usize,
    pub(super) frames: usize,
    pub(super) slots: usize,
    pub(super) layers: usize,
    pub(super) layer: usize,
}

impl Call {
    fn heads(&self) -> usize {
        self.d / HEAD_DIM
    }

    fn chunks(&self) -> usize {
        self.frames.div_ceil(CHUNK)
    }

    /// The first frame of the chunk and its frame count.
    fn frames_here(&self) -> (usize, usize) {
        let j0 = self.chunk * CHUNK;
        (j0, (self.frames - j0).min(CHUNK))
    }

    /// Word offset of the chunk's first frame in the window's K (`half` 0) or V (`half` 1)
    /// block of this head, or `None` for a slot outside the lane.
    fn block(&self, half: usize) -> Option<usize> {
        let slot = usize::try_from(self.slot)
            .ok()
            .filter(|s| *s < self.slots)?;
        let head_block = (((slot * self.layers + self.layer) * 2 + half) * self.heads()
            + self.head)
            * self.frames
            * HEAD_DIM;
        Some((head_block + self.chunk * CHUNK * HEAD_DIM) / 2)
    }

    /// Index of `(row, head)`'s first entry in a `[rows][heads][n]` buffer.
    fn row_head(&self, n: usize) -> usize {
        (self.row * self.heads() + self.head) * n
    }
}

/// Copies `n` rows of 32 words from `src[first..]` into the staged chunk, padded rows.
///
/// # Safety
///
/// `dst` holds `n` padded rows; `src` holds `first + 32 · n` words.
#[inline(always)]
unsafe fn stage(dst: *mut u32, src: &[u32], first: usize, n: usize) {
    let mut i = thread::threadIdx_x() as usize;
    while i < n * (HEAD_DIM / 2) {
        let (row, word) = (i / (HEAD_DIM / 2), i % (HEAD_DIM / 2));
        // SAFETY: `row < n`, inside the staged chunk (caller's contract).
        unsafe { *dst.add(row * ROW_PITCH + word) = src[first + i] };
        i += thread::blockDim_x() as usize;
    }
}

/// The shared arrays of [`scores`]: the key chunk `[KEY_WORDS]`, the scaled query `[64]` and the
/// chunk's scores `[CHUNK]`.
pub(super) struct ScoreShared {
    pub(super) keys: *mut u32,
    pub(super) query: *mut f32,
    pub(super) chunk: *mut f32,
}

/// See [`super::wdec_cross_scores`].
///
/// # Safety
///
/// Every thread of a block of [`super::ATTN_THREADS`] threads calls it; the buffers hold the
/// shapes of [`super::wdec_cross_scores`]; `shared` points at the block's own arrays.
#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "the kernel's buffers, passed through from its parameter list"
)]
pub(super) unsafe fn scores(
    q: &[u16],
    xkv: &[u32],
    scores: &mut DisjointSlice<f32>,
    stat: &mut DisjointSlice<f32>,
    call: &Call,
    shared: &ScoreShared,
) {
    let tid = thread::threadIdx_x() as usize;
    let (j0, n) = call.frames_here();
    let keys = call.block(0);
    if let Some(first) = keys {
        // SAFETY: the chunk's `n` rows of the window's K block, inside `xkv`.
        unsafe { stage(shared.keys, xkv, first, n) };
    }
    if tid < HEAD_DIM {
        let value = f32_of(q[call.row * call.d + call.head * HEAD_DIM + tid]);
        // SAFETY: `tid < 64`.
        unsafe { *shared.query.add(tid) = round_f16(value * 0.125) };
    }
    thread::sync_threads();

    if tid < CHUNK {
        let a = if tid >= n {
            f32::NEG_INFINITY
        } else if keys.is_none() {
            f32::NAN
        } else {
            let mut a = 0.0f32;
            let mut w = 0;
            while w < HEAD_DIM / 2 {
                // SAFETY: row `tid < n` of the staged keys and word `w < 32` of the query pair.
                let (k0, k1) = pair_of(unsafe { *shared.keys.add(tid * ROW_PITCH + w) });
                // SAFETY: `2w + 1 < 64`.
                a += unsafe { *shared.query.add(2 * w) * k0 + *shared.query.add(2 * w + 1) * k1 };
                w += 1;
            }
            round_f16(a)
        };
        // SAFETY: `tid < CHUNK`.
        unsafe { *shared.chunk.add(tid) = a };
        if tid < n {
            // SAFETY: frame `j0 + tid` of `(row, head)` is this thread's alone; the launcher
            // checks `scores` holds `rows · heads · frames` values.
            unsafe { *scores.get_unchecked_mut(call.row_head(call.frames) + j0 + tid) = a };
        }
    }
    thread::sync_threads();

    if tid < 32 {
        // SAFETY: `tid + 32 < CHUNK`, written before the barrier.
        let (a, b) = unsafe { (*shared.chunk.add(tid), *shared.chunk.add(tid + 32)) };
        let mut m = a.max(b);
        let mut offset = 16u32;
        while offset > 0 {
            m = m.max(warp::shuffle_xor_f32(m, offset));
            offset >>= 1;
        }
        let term = |x: f32| {
            if x == f32::NEG_INFINITY {
                0.0
            } else {
                (x - m).exp()
            }
        };
        let mut s = term(a) + term(b);
        let mut offset = 16u32;
        while offset > 0 {
            s += warp::shuffle_xor_f32(s, offset);
            offset >>= 1;
        }
        if tid == 0 {
            let at = (call.row_head(call.chunks()) + call.chunk) * 2;
            // SAFETY: the chunk's statistics are this block's alone; the launcher checks `stat`
            // holds `rows · heads · chunks` pairs.
            unsafe {
                *stat.get_unchecked_mut(at) = m;
                *stat.get_unchecked_mut(at + 1) = s;
            }
        }
    }
}

/// Where [`pv`] writes captured probabilities.
pub(super) struct Capture {
    pub(super) flags: u32,
    pub(super) pos: usize,
    pub(super) positions: usize,
    pub(super) replay_rows: usize,
    pub(super) heads: usize,
    pub(super) pitch: usize,
}

/// The shared arrays of [`pv`]: the value chunk `[VALUE_WORDS]`, the chunk's probabilities
/// `[CHUNK]` and the partial sums `[RED_LEN]`.
pub(super) struct PvShared {
    pub(super) values: *mut u32,
    pub(super) probs: *mut f32,
    pub(super) red: *mut f32,
}

/// See [`super::wdec_cross_pv`].
///
/// # Safety
///
/// As [`scores`], for the shapes of [`super::wdec_cross_pv`].
#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "the kernel's buffers, passed through from its parameter list"
)]
#[expect(
    clippy::erasing_op,
    clippy::identity_op,
    reason = "`seq!` unrolls the column loop with literal indices, so `2 * 0` reads as constant arithmetic"
)]
pub(super) unsafe fn pv(
    scores: &[f32],
    stat: &[f32],
    xkv: &[u32],
    aslot: &[i32],
    part: &mut DisjointSlice<f32>,
    align: &mut DisjointSlice<u16>,
    call: &Call,
    capture: &Capture,
    shared: &PvShared,
) {
    let tid = thread::threadIdx_x() as usize;
    let (j0, n) = call.frames_here();
    let chunks = call.chunks();
    let stats = call.row_head(chunks) * 2;
    let mut m = f32::NEG_INFINITY;
    let mut c = 0;
    while c < chunks {
        m = m.max(stat[stats + 2 * c]);
        c += 1;
    }
    let mut sum = 0.0f32;
    let mut c = 0;
    while c < chunks {
        sum += stat[stats + 2 * c + 1] * (stat[stats + 2 * c] - m).exp();
        c += 1;
    }
    if tid < n {
        let s = scores[call.row_head(call.frames) + j0 + tid];
        // SAFETY: `tid < n <= CHUNK`.
        unsafe { *shared.probs.add(tid) = round_f16((s - m).exp() / sum) };
    }
    let values = call.block(1);
    if let Some(first) = values {
        // SAFETY: the chunk's `n` rows of the window's V block, inside `xkv`.
        unsafe { stage(shared.values, xkv, first, n) };
    }
    thread::sync_threads();

    let (group, sub) = (tid / 8, tid % 8);
    let mut acc = [0.0f32; 8];
    let mut jj = group;
    while jj < n {
        // SAFETY: `jj < n`, written before the barrier.
        let p = unsafe { *shared.probs.add(jj) };
        seq!(K in 0..4 {
            // SAFETY: row `jj < n` of the staged values, word `4 · sub + K < 32`.
            let (v0, v1) = pair_of(unsafe { *shared.values.add(jj * ROW_PITCH + sub * 4 + K) });
            acc[2 * K] += p * v0;
            acc[2 * K + 1] += p * v1;
        });
        jj += FRAME_GROUPS;
    }
    seq!(K in 0..8 {
        // SAFETY: `group < 16` and `8 · sub + K < 64`, inside the partials.
        unsafe {
            *shared.red.add(group * (HEAD_DIM + 1) + sub * 8 + K) =
                if values.is_some() { acc[K] } else { f32::NAN };
        }
    });
    thread::sync_threads();

    if tid < HEAD_DIM {
        let mut s = 0.0f32;
        let mut g = 0;
        while g < FRAME_GROUPS {
            // SAFETY: written by every group before the barrier.
            s += unsafe { *shared.red.add(g * (HEAD_DIM + 1) + tid) };
            g += 1;
        }
        let at = (call.row_head(chunks) + call.chunk) * HEAD_DIM + tid;
        // SAFETY: column `tid` of the chunk's partial is this thread's alone; the launcher
        // checks `part` holds `rows · heads · chunks · 64` values.
        unsafe { *part.get_unchecked_mut(at) = s };
    }

    let index = call.layer * call.heads() + call.head;
    if capture.flags & flag::CAPTURE != 0
        && call.row < capture.replay_rows
        && index < aslot.len()
        && tid < n
    {
        let k = aslot[index];
        if k >= 0 && (k as usize) < capture.heads {
            let line = (call.row * capture.positions + capture.pos) * capture.heads + k as usize;
            let at = line * capture.pitch + j0 + tid;
            if at < align.len() {
                // SAFETY: `at < align.len()`; frame `j0 + tid` of this row, position and head is
                // this thread's alone; the probabilities were written before the barriers.
                unsafe { *align.get_unchecked_mut(at) = f16_of(*shared.probs.add(tid)) };
            }
        }
    }
}
