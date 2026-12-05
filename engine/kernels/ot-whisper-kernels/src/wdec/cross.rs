// SPDX-License-Identifier: Apache-2.0
//! The bodies of [`super::wdec_cross_scores`] and [`super::wdec_cross_pv`]: one 64-frame chunk
//! of one head of one group per block of [`super::ATTN_THREADS`] threads.
//!
//! mimizuku `cross_scores` and `cross_pv` (`whisper.cu:368-441` at `0a0aced`): FP16 scores and
//! per-chunk `(max, Σ exp)` statistics, then the global softmax from the statistics and the
//! chunk's share of `P · V`. Widened to a group (WN-4): the `W` rows of a group are one window's
//! beams, so the block stages the chunk's keys or values in shared memory **once** and every row
//! of the group reads them from there, instead of each row reading the window's K and V from
//! memory, which is the dominant traffic of a decode step (plan section 2.5). Staged rows are
//! padded to 33 words, so the threads reading one column of 32 rows hit 32 banks.

use cuda_device::{DisjointSlice, thread, warp};
use seq_macro::seq;

use super::{CHUNK, HEAD_DIM, MAX_WIDTH, flag};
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

/// One block's place: its group, chunk and head, the window's K/V slot, and which of the
/// group's rows are live and at which positions.
pub(super) struct Call {
    pub(super) group: usize,
    pub(super) width: usize,
    /// Bit `k` set when row `group · width + k` is live.
    pub(super) live: u32,
    /// Bit `k` set when row `group · width + k` has `CAPTURE`.
    pub(super) capture: u32,
    /// The position of each live row.
    pub(super) pos: [u32; MAX_WIDTH],
    pub(super) chunk: usize,
    pub(super) head: usize,
    pub(super) slot: i32,
    pub(super) d: usize,
    pub(super) frames: usize,
    pub(super) slots: usize,
    pub(super) layers: usize,
    pub(super) layer: usize,
}

/// The live rows of `group`: `(live mask, capture mask, positions)`.
#[inline(always)]
pub(super) fn group_rows(
    flags: &[u32],
    pos: &[i32],
    (group, width): (usize, usize),
    positions: usize,
) -> (u32, u32, [u32; MAX_WIDTH]) {
    let (mut live, mut capture, mut at) = (0u32, 0u32, [0u32; MAX_WIDTH]);
    let mut k = 0;
    while k < width && k < MAX_WIDTH {
        let row = group * width + k;
        if let Some(p) = super::live(flags, pos, row, positions) {
            live |= 1 << k;
            at[k] = p as u32;
            if flags[row] & flag::CAPTURE != 0 {
                capture |= 1 << k;
            }
        }
        k += 1;
    }
    (live, capture, at)
}

impl Call {
    fn heads(&self) -> usize {
        self.d / HEAD_DIM
    }

    fn chunks(&self) -> usize {
        self.frames.div_ceil(CHUNK)
    }

    fn is_live(&self, k: usize) -> bool {
        self.live >> k & 1 != 0
    }

    /// The lane row of the group's row `k`.
    fn row(&self, k: usize) -> usize {
        self.group * self.width + k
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
    fn row_head(&self, row: usize, n: usize) -> usize {
        (row * self.heads() + self.head) * n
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

/// `value` combined over the warp with `combine`, returned to every lane.
#[inline(always)]
fn warp_reduce(value: f32, combine: impl Fn(f32, f32) -> f32) -> f32 {
    let mut v = value;
    let mut offset = 16u32;
    while offset > 0 {
        v = combine(v, warp::shuffle_xor_f32(v, offset));
        offset >>= 1;
    }
    v
}

/// The shared arrays of [`scores`]: the key chunk `[KEY_WORDS]`, the group's scaled queries
/// `[MAX_WIDTH · 64]` and its chunk scores `[MAX_WIDTH · CHUNK]`.
pub(super) struct ScoreShared {
    pub(super) keys: *mut u32,
    pub(super) query: *mut f32,
    pub(super) chunk: *mut f32,
}

/// See [`super::wdec_cross_scores`].
///
/// # Safety
///
/// Every thread of a block of [`super::ATTN_THREADS`] threads calls it; `call.width <=
/// MAX_WIDTH`; the buffers hold the shapes of [`super::wdec_cross_scores`]; `shared` points at
/// the block's own arrays.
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
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let (j0, n) = call.frames_here();
    let keys = call.block(0);
    if let Some(first) = keys {
        // SAFETY: the chunk's `n` rows of the window's K block, inside `xkv`.
        unsafe { stage(shared.keys, xkv, first, n) };
    }
    let mut i = tid;
    while i < call.width * HEAD_DIM {
        let (k, c) = (i / HEAD_DIM, i % HEAD_DIM);
        if call.is_live(k) {
            let value = f32_of(q[call.row(k) * call.d + call.head * HEAD_DIM + c]);
            // SAFETY: `i < width · 64 <= MAX_WIDTH · 64`.
            unsafe { *shared.query.add(i) = round_f16(value * 0.125) };
        }
        i += threads;
    }
    thread::sync_threads();

    // One (row, frame) pair per thread and pass: a warp takes 32 frames of one row, so the
    // query reads broadcast and the padded key rows fall in distinct banks.
    let mut i = tid;
    while i < call.width * CHUNK {
        let (k, jj) = (i / CHUNK, i % CHUNK);
        if call.is_live(k) {
            let a = if jj >= n {
                f32::NEG_INFINITY
            } else if keys.is_none() {
                f32::NAN
            } else {
                let mut a = 0.0f32;
                let mut w = 0;
                while w < HEAD_DIM / 2 {
                    // SAFETY: staged row `jj < n`, word `w < 32`; query `k`'s pair `w`.
                    let (k0, k1) = pair_of(unsafe { *shared.keys.add(jj * ROW_PITCH + w) });
                    // SAFETY: `k · 64 + 2w + 1 < MAX_WIDTH · 64`.
                    a += unsafe {
                        *shared.query.add(k * HEAD_DIM + 2 * w) * k0
                            + *shared.query.add(k * HEAD_DIM + 2 * w + 1) * k1
                    };
                    w += 1;
                }
                round_f16(a)
            };
            // SAFETY: `i < width · CHUNK`.
            unsafe { *shared.chunk.add(i) = a };
            if jj < n {
                let at = call.row_head(call.row(k), call.frames) + j0 + jj;
                // SAFETY: frame `j0 + jj` of `(row, head)` is this thread's alone; the launcher
                // checks `scores` holds `rows · heads · frames` values.
                unsafe { *scores.get_unchecked_mut(at) = a };
            }
        }
        i += threads;
    }
    thread::sync_threads();

    // One warp per row: the chunk's maximum and sum of exponentials.
    let (warp_index, lane) = (tid / 32, tid % 32);
    let mut k = warp_index;
    while k < call.width {
        if call.is_live(k) {
            // SAFETY: `k · CHUNK + lane + 32 < MAX_WIDTH · CHUNK`, written before the barrier.
            let (a, b) = unsafe {
                (
                    *shared.chunk.add(k * CHUNK + lane),
                    *shared.chunk.add(k * CHUNK + lane + 32),
                )
            };
            let m = warp_reduce(a.max(b), f32::max);
            let term = |x: f32| {
                if x == f32::NEG_INFINITY {
                    0.0
                } else {
                    (x - m).exp()
                }
            };
            let s = warp_reduce(term(a) + term(b), |x, y| x + y);
            if lane == 0 {
                let at = (call.row_head(call.row(k), call.chunks()) + call.chunk) * 2;
                // SAFETY: the chunk's statistics of this row are this warp's alone; the launcher
                // checks `stat` holds `rows · heads · chunks` pairs.
                unsafe {
                    *stat.get_unchecked_mut(at) = m;
                    *stat.get_unchecked_mut(at + 1) = s;
                }
            }
        }
        k += threads / 32;
    }
}

/// Where [`pv`] writes captured probabilities.
pub(super) struct Capture {
    pub(super) positions: usize,
    pub(super) replay_rows: usize,
    pub(super) heads: usize,
    pub(super) pitch: usize,
}

/// The shared arrays of [`pv`]: the value chunk `[VALUE_WORDS]`, the group's probabilities
/// `[MAX_WIDTH · CHUNK]`, the partial sums `[RED_LEN]` and each row's `(max, sum)`
/// `[2 · MAX_WIDTH]`.
pub(super) struct PvShared {
    pub(super) values: *mut u32,
    pub(super) probs: *mut f32,
    pub(super) red: *mut f32,
    pub(super) stats: *mut f32,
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
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let (j0, n) = call.frames_here();
    let chunks = call.chunks();
    let values = call.block(1);
    if let Some(first) = values {
        // SAFETY: the chunk's `n` rows of the window's V block, inside `xkv`.
        unsafe { stage(shared.values, xkv, first, n) };
    }
    if tid < call.width && call.is_live(tid) {
        let stats = call.row_head(call.row(tid), chunks) * 2;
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
        // SAFETY: `tid < width <= MAX_WIDTH`.
        unsafe {
            *shared.stats.add(2 * tid) = m;
            *shared.stats.add(2 * tid + 1) = sum;
        }
    }
    thread::sync_threads();
    let mut i = tid;
    while i < call.width * CHUNK {
        let (k, jj) = (i / CHUNK, i % CHUNK);
        if call.is_live(k) && jj < n {
            let s = scores[call.row_head(call.row(k), call.frames) + j0 + jj];
            // SAFETY: `i < width · CHUNK`; row `k`'s statistics were written before the barrier.
            unsafe {
                let (m, sum) = (*shared.stats.add(2 * k), *shared.stats.add(2 * k + 1));
                *shared.probs.add(i) = round_f16((s - m).exp() / sum);
            }
        }
        i += threads;
    }
    thread::sync_threads();

    let (group, sub) = (tid / 8, tid % 8);
    let index = call.layer * call.heads() + call.head;
    let mut k = 0;
    while k < call.width {
        if call.is_live(k) {
            let probs = k * CHUNK;
            let mut acc = [0.0f32; 8];
            let mut jj = group;
            while jj < n {
                // SAFETY: `probs + jj < MAX_WIDTH · CHUNK`, written before the barrier.
                let p = unsafe { *shared.probs.add(probs + jj) };
                seq!(K in 0..4 {
                    // SAFETY: staged row `jj < n`, word `4 · sub + K < 32`.
                    let (v0, v1) =
                        pair_of(unsafe { *shared.values.add(jj * ROW_PITCH + sub * 4 + K) });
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
            let row = call.row(k);
            if tid < HEAD_DIM {
                let mut s = 0.0f32;
                let mut g = 0;
                while g < FRAME_GROUPS {
                    // SAFETY: written by every frame group before the barrier.
                    s += unsafe { *shared.red.add(g * (HEAD_DIM + 1) + tid) };
                    g += 1;
                }
                let at = (call.row_head(row, chunks) + call.chunk) * HEAD_DIM + tid;
                // SAFETY: column `tid` of the row's chunk partial is this thread's alone; the
                // launcher checks `part` holds `rows · heads · chunks · 64` values.
                unsafe { *part.get_unchecked_mut(at) = s };
            }
            if call.capture >> k & 1 != 0 && row < capture.replay_rows && index < aslot.len() {
                let slot = aslot[index];
                let line = (row * capture.positions + call.pos[k] as usize) * capture.heads;
                let mut jj = tid;
                while slot >= 0 && (slot as usize) < capture.heads && jj < n {
                    let at = (line + slot as usize) * capture.pitch + j0 + jj;
                    if at < align.len() {
                        // SAFETY: `at < align.len()`; frame `j0 + jj` of this row, position and
                        // head is this thread's alone; written before the barriers.
                        unsafe {
                            *align.get_unchecked_mut(at) = f16_of(*shared.probs.add(probs + jj))
                        };
                    }
                    jj += threads;
                }
            }
            // The next row rewrites the partials.
            thread::sync_threads();
        }
        k += 1;
    }
}
