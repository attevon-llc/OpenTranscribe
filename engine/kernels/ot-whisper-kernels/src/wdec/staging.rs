// SPDX-License-Identifier: Apache-2.0
//! Index arithmetic of the cross-attention kernels' chunk staging (`super::cross`): which 16-byte
//! quads of a chunk each thread loads, and where each word lands in shared memory.
//!
//! Plain functions with no device intrinsics, so `ot-whisper/tests/wdec_cross_staging.rs`
//! includes this file and checks the same lines on a CPU: every word of the chunk is staged
//! exactly once, at the place the one-word-at-a-time loop put it, and a warp's stores hit 32
//! distinct banks. `super::cross` ties the constants below to the area's own.

/// FP16 values of one staged row: one head's 64 columns (`wdec::HEAD_DIM`).
pub const ROW_HALVES: usize = 64;

/// Rows of a chunk (`wdec::CHUNK`).
pub const CHUNK_ROWS: usize = 64;

/// Threads per block (`wdec::ATTN_THREADS`).
pub const THREADS: usize = 128;

/// Words of one staged row, padded by one word so the 32 lanes reading one column of 32 rows
/// hit 32 banks.
pub const ROW_PITCH: usize = ROW_HALVES / 2 + 1;

/// 16-byte quads (8 FP16 values) of one row.
pub const ROW_QUADS: usize = ROW_HALVES / 8;

/// Quads of a full chunk each thread loads; the `seq!` ranges of `super::cross` are this number.
pub const QUADS_PER_THREAD: usize = CHUNK_ROWS * ROW_QUADS / THREADS;
const _: () = assert!(
    QUADS_PER_THREAD == 4 && QUADS_PER_THREAD * THREADS == CHUNK_ROWS * ROW_QUADS,
    "the `seq!` ranges of the staging are literal"
);

/// The chunk quad (or chunk entry, in a pass over `THREADS · k` entries) thread `tid` takes as
/// its `k`-th.
#[inline(always)]
pub fn quad_index(tid: usize, k: usize) -> usize {
    tid + k * THREADS
}

/// Whether chunk quad `i` lies inside a chunk of `rows` rows.
#[inline(always)]
pub fn in_chunk(i: usize, rows: usize) -> bool {
    i < rows * ROW_QUADS
}

/// The staged word that word `w < 4` of chunk quad `i` goes to: row `i / 8`, word
/// `4 · (i % 8) + w` of that row, rows [`ROW_PITCH`] words apart.
#[inline(always)]
pub fn staged_word(i: usize, w: usize) -> usize {
    (i / ROW_QUADS) * ROW_PITCH + 4 * (i % ROW_QUADS) + w
}

/// A word offset into the slots as an offset in quads, or `None` when it is not a whole number
/// of quads (a kernel then stages nothing and writes NaNs, as for a slot outside the lane).
#[inline(always)]
pub fn quad_offset(word: usize) -> Option<usize> {
    if word.is_multiple_of(4) {
        Some(word / 4)
    } else {
        None
    }
}
