// SPDX-License-Identifier: Apache-2.0
//! Block-wide pieces of the search kernels: the arithmetic's rounding, the arg-max of ranked
//! values, and CTranslate2's log-softmax shift over a row.

use cuda_device::{thread, warp};

use super::pure::rank::{Ranked, best};
use crate::common::{block_max, block_sum, round_f16};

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

/// The best of `value` over the block by [`super::pure::rank::before`], returned to every thread.
///
/// # Safety
///
/// As `crate::common::block_reduce`: every thread of a block of a multiple of 32 threads calls
/// it, and `keys` and `ids` point at `MAX_WARPS` slots of shared memory each that nothing else
/// uses meanwhile.
#[inline(always)]
pub unsafe fn block_best(value: Ranked, keys: *mut f32, ids: *mut u32) -> Ranked {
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
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let mut local = f32::NEG_INFINITY;
    let mut i = tid;
    while i < n {
        // SAFETY: `i < n` (caller's contract).
        local = local.max(unsafe { *row.add(i) });
        i += threads;
    }
    // SAFETY: every thread reaches this call (caller's contract).
    let max = unsafe { block_max(local, scratch) };
    let mut sum = 0.0f32;
    let mut i = tid;
    while i < n {
        // SAFETY: as above.
        sum += (unsafe { *row.add(i) } - max).exp();
        i += threads;
    }
    // SAFETY: as above.
    let total = unsafe { block_sum(sum, scratch) };
    -max - total.ln()
}
