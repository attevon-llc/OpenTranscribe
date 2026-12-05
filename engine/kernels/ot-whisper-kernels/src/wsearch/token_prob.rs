// SPDX-License-Identifier: Apache-2.0
//! `wsearch_token_prob`: the probability of each forced next token in the alignment replay, a
//! softmax over the text vocabulary (ids below `<|endoftext|>`) gathered at the token (WN plan
//! section 2.4, row 24; WN-7).
//!
//! CTranslate2's `align` (`src/models/whisper.cc:494-502` at v4.8.4) softmaxes the logits with
//! a length of `eot`, so an id at or past `eot` has probability 0, and gathers at the output id of
//! each input position. Host reference: `ot_whisper::reference::align::token_prob`.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use super::block::round_to;
use super::lane::flag;
use crate::common::{MAX_WARPS, block_max, block_sum};

/// For every `FORCED` row still running: `tprob[r][p] = P(tok[r][p + 1])` at its fed position
/// `p`, then `pos += 1`; at the forced sequence's last position (`plen - 1`) the row is marked
/// `DONE` instead. Logits are the step's raw rows `[R][V]`, rounded to the arithmetic's type
/// first. One block per row, `R` blocks, a multiple of 32 threads.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wsearch_token_prob(
    logits: &[f32],
    tok: &[i32],
    mut pos: DisjointSlice<i32>,
    plen: &[i32],
    mut flags: DisjointSlice<u32>,
    mut tprob: DisjointSlice<f32>,
    positions: u32,
    vocab: u32,
    eot: u32,
    f16_scores: u32,
) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to this block's reduction scratch.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let (t, v, f16) = (positions as usize, vocab as usize, f16_scores != 0);
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let r = thread::blockIdx_x() as usize;
    // SAFETY (this block): `r < R`, positions `< T`, ids `< V`, checked by the launcher; this
    // block alone writes row `r`'s position, flags and probabilities.
    unsafe {
        let fr = *flags.as_mut_ptr().add(r);
        if fr & flag::ACTIVE == 0 || fr & flag::FORCED == 0 || fr & flag::DONE != 0 {
            return;
        }
        let p = *pos.as_mut_ptr().add(r) as usize;
        if p + 1 >= (plen[r] as usize).min(t) {
            if tid == 0 {
                *flags.as_mut_ptr().add(r) |= flag::DONE;
            }
            return;
        }
        let text = (eot as usize).min(v);
        let row = logits[r * v..].as_ptr();
        let mut local = f32::NEG_INFINITY;
        let mut i = tid;
        while i < text {
            local = local.max(round_to(*row.add(i), f16));
            i += threads;
        }
        let max = block_max(local, scratch);
        let mut sum = 0.0f32;
        let mut i = tid;
        while i < text {
            sum += (round_to(*row.add(i), f16) - max).exp();
            i += threads;
        }
        let total = block_sum(sum, scratch);
        if tid == 0 {
            let next = tok[r * t + p + 1] as usize;
            let prob = if next < text {
                round_to(
                    (round_to(*row.add(next), f16) - max).exp() * (1.0 / total),
                    f16,
                )
            } else {
                0.0
            };
            *tprob.as_mut_ptr().add(r * t + p) = prob;
            *pos.as_mut_ptr().add(r) = (p + 1) as i32;
        }
    }
}
