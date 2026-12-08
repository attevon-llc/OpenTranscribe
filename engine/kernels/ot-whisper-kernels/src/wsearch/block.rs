// SPDX-License-Identifier: Apache-2.0
//! Block-wide pieces of the search kernels: the arithmetic's rounding, the arg-max of ranked
//! values, and CTranslate2's log-softmax shift over a row.

use cuda_device::{thread, warp};
use seq_macro::seq;

use super::pure::rank::{Ranked, best};
use crate::common::{block_max, block_sum, round_f16};

/// Values of a row a thread loads before it uses the first of them in [`strided`]; the `seq!`
/// literals below are this number.
pub const AHEAD: usize = 8;
const _: () = assert!(AHEAD == 8, "the `seq!` ranges of `strided` are literal");

/// Calls `f(i, row[i])` for this thread's share of `row[start..n]`, `i = start + tid, start + tid +
/// threads, …`, in that order, loading [`AHEAD`] values before using the first.
///
/// A search kernel has one block per row, and a row's few warps cannot hide a global load's
/// latency when each iteration loads one value and waits for it: the pass is latency-bound, not
/// bandwidth-bound. The loads of a group are independent, so they are in flight together. The
/// calls, and so every sum or comparison made in them, keep the plain loop's order, so each
/// result is the same bits as before.
///
/// # Safety
///
/// `row` holds `n` values the thread may read.
#[inline(always)]
pub unsafe fn strided(row: *const f32, start: usize, n: usize, mut f: impl FnMut(usize, f32)) {
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let mut i = start + tid;
    while i + (AHEAD - 1) * threads < n {
        let mut v = [0.0f32; AHEAD];
        seq!(U in 0..8 {
            // SAFETY: `i + U · threads < n` (loop condition, `U < AHEAD`); caller's contract.
            v[U] = unsafe { *row.add(i + U * threads) };
        });
        seq!(U in 0..8 {
            f(i + U * threads, v[U]);
        });
        i += AHEAD * threads;
    }
    while i < n {
        // SAFETY: `i < n`; caller's contract.
        f(i, unsafe { *row.add(i) });
        i += threads;
    }
}

/// `value` as the arithmetic stores it: FP16 for the GPU baseline, unchanged for FP32
/// (`ot_whisper::reference::search::Arithmetic::round`).
#[inline(always)]
pub fn round_to(value: f32, f16_scores: bool) -> f32 {
    if f16_scores { round_f16(value) } else { value }
}

/// The value a banned token's logit is set to: minus infinity under FP16 (a half cannot hold
/// `f32::MIN`), the finite `f32::MIN` under FP32 (`include/ctranslate2/decoding_utils.h:35-40`).
#[inline(always)]
pub fn disabled(f16_scores: bool) -> f32 {
    if f16_scores {
        f32::NEG_INFINITY
    } else {
        f32::MIN
    }
}

/// `row[i] = f(row[i])` for this thread's share of `row[..n]` (as [`strided`]), loading
/// [`AHEAD`] values before writing the first: each element is its own, so the result is the plain
/// loop's.
///
/// # Safety
///
/// `row` holds `n` values the thread may read and write, and no other thread of the grid reads or
/// writes this thread's elements meanwhile.
#[inline(always)]
pub unsafe fn strided_update(row: *mut f32, n: usize, f: impl Fn(f32) -> f32) {
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let mut i = tid;
    while i + (AHEAD - 1) * threads < n {
        let mut v = [0.0f32; AHEAD];
        seq!(U in 0..8 {
            // SAFETY: `i + U · threads < n` (loop condition, `U < AHEAD`); caller's contract.
            v[U] = unsafe { *row.add(i + U * threads) };
        });
        seq!(U in 0..8 {
            // SAFETY: as above.
            unsafe { *row.add(i + U * threads) = f(v[U]) };
        });
        i += AHEAD * threads;
    }
    while i < n {
        // SAFETY: `i < n`; caller's contract.
        unsafe { *row.add(i) = f(*row.add(i)) };
        i += threads;
    }
}

/// The best of `value` over the block by [`super::pure::rank::before`], returned to every thread.
///
/// # Safety
///
/// As `crate::common::block_reduce`: every thread of a block of a multiple of 32 threads calls
/// it, and `keys` and `ids` point at `MAX_WARPS` slots of shared memory each that nothing else
/// uses meanwhile.
#[inline(always)]
pub unsafe fn block_best(value: Ranked, keys: *mut f32, ids: *mut u32) -> Ranked {
    let mut v = warp_best(value);
    let warp_index = thread::threadIdx_x() as usize / 32;
    let lane = warp::lane_id() as usize;
    let warps = thread::blockDim_x() as usize / 32;
    thread::sync_threads();
    if lane == 0 {
        // SAFETY: `warp_index < MAX_WARPS`, a block has at most 1024 threads.
        unsafe {
            *keys.add(warp_index) = v.key;
            *ids.add(warp_index) = v.id;
        }
    }
    thread::sync_threads();
    v = if lane < warps {
        // SAFETY: every warp wrote its slot before the barrier; `lane < 32`.
        unsafe {
            Ranked {
                key: *keys.add(lane),
                id: *ids.add(lane),
            }
        }
    } else {
        Ranked::EMPTY
    };
    warp_best(v)
}

/// The best of `value` over the warp by [`super::pure::rank::before`], returned to every lane: an
/// xor butterfly of shuffles, no barrier.
///
/// Every lane of the warp calls it.
#[inline(always)]
pub fn warp_best(value: Ranked) -> Ranked {
    let mut v = value;
    let mut offset = 16u32;
    while offset > 0 {
        let other = Ranked {
            key: warp::shuffle_xor_f32(v.key, offset),
            id: warp::shuffle_xor(v.id, offset),
        };
        v = best(v, other);
        offset >>= 1;
    }
    v
}

/// CTranslate2's log-softmax shift of a row of `n` values, `-max - ln(Σ exp(x - max))`
/// (`src/cpu/kernels.cc:431-451`): its log probabilities are `round(x + shift)`.
///
/// # Safety
///
/// Every thread of the block calls it; `row` holds `n` values every thread may read (written
/// before the caller's last barrier); `scratch` is `MAX_WARPS` slots of shared memory.
#[inline(always)]
pub unsafe fn log_softmax_shift(row: *const f32, n: usize, scratch: *mut f32) -> f32 {
    let mut local = f32::NEG_INFINITY;
    // SAFETY: `row` holds `n` values (caller's contract).
    unsafe { strided(row, 0, n, |_, x| local = local.max(x)) };
    // SAFETY: every thread reaches this call (caller's contract).
    let max = unsafe { block_max(local, scratch) };
    let mut sum = 0.0f32;
    // SAFETY: as above.
    unsafe { strided(row, 0, n, |_, x| sum += (x - max).exp()) };
    // SAFETY: as above.
    let total = unsafe { block_sum(sum, scratch) };
    -max - total.ln()
}
