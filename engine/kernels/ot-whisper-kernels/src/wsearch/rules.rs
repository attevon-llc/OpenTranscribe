// SPDX-License-Identifier: Apache-2.0
//! `wsearch_rules`: CTranslate2's logit processors on each row that chooses in this step, in
//! place, and the no-speech probability at the `<|startoftranscript|>` position (WN plan section
//! 2.4, row 19).
//!
//! Host reference: `ot_whisper::reference::search::LogitRules::apply` and `no_speech_prob`
//! (LN-C3; CTranslate2 `src/decoding.cc:1090-1120`, `src/models/whisper.cc:129-143, 742-862`).
//! The order is the reference's: every logit rounded to the arithmetic's type, the repetition
//! penalty from the rounded values, then the bans, written as one disabled value; the timestamp
//! mass check reads the row with every earlier ban written. The temperature belongs to the
//! sampler (`ot_whisper::reference::search::sample`), as upstream applies it there. mimizuku's
//! `argmax_tok` (`whisper.cu:455-493` at `0a0aced`) is the shape of the suppression loop.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use super::block::{disabled, log_softmax_shift, round_to};
use super::lane::{Geometry, MAX_POSITIONS, ctl, flag, gstate};
use super::pure::rules::{Special, ngram_ban, penalised, timestamp_mass_wins, timestamp_plan};
use crate::common::{MAX_WARPS, block_max, block_sum};

/// The logit rules over the rows `logits` `[R][V]` (FP32, rounded in place to the arithmetic's
/// type when `f16_scores` is 1) for every row that chooses its next token in this step; the
/// no-speech probability into `nsp[first row]` when the first row is fed `<|startoftranscript|>`.
///
/// Lane-wide rules are arguments: the suppressed ids, the ids suppressed at the first step (empty
/// when `suppress_blank` is off), the special tokens and the n-gram size (0 disables). One block
/// per row, `R` blocks, a multiple of 32 threads.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wsearch_rules(
    mut logits: DisjointSlice<f32>,
    tok: &[i32],
    hist: &[i32],
    pos: &[i32],
    plen: &[i32],
    flags: &[u32],
    ctl: &[u32],
    gstate: &[u32],
    mut nsp: DisjointSlice<f32>,
    suppress: &[u32],
    suppress_begin: &[u32],
    width: u32,
    positions: u32,
    vocab: u32,
    ctl_words: u32,
    gstate_words: u32,
    eot: u32,
    no_speech: u32,
    no_timestamps: u32,
    ngram: u32,
    f16_scores: u32,
) {
    static mut GEN: SharedArray<u32, MAX_POSITIONS> = SharedArray::UNINIT;
    static mut ORIG: SharedArray<f32, MAX_POSITIONS> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: raw pointers to this block's shared arrays; each use below is fenced by barriers.
    let (gen_ptr, orig, scratch) = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut GEN),
            SharedArray::as_raw_mut_ptr(&raw mut ORIG),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        )
    };
    let t = positions as usize;
    let geo = Geometry {
        width: width as usize,
        positions: t,
        vocab: vocab as usize,
        rows: tok.len() / t,
        ctl_words: ctl_words as usize,
        gstate_words: gstate_words as usize,
    };
    let v = geo.vocab;
    let f16 = f16_scores != 0;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let r = thread::blockIdx_x() as usize;
    let (g, k) = (r / geo.width, r % geo.width);
    let row0 = g * geo.width;
    let f0 = flags[row0];
    if gstate[geo.gs(g, gstate::STATUS)] == gstate::DONE
        || f0 & flag::ACTIVE == 0
        || f0 & flag::FORCED != 0
    {
        return;
    }
    let plen0 = plen[row0] as usize;
    // SAFETY: rows are disjoint across blocks; the launcher checks `logits` holds `R` rows of `V`.
    let row = unsafe { logits.as_mut_ptr().add(r * v) };
    let gen_len = if gstate[geo.gs(g, gstate::PHASE)] == 0 {
        if k != 0 {
            return;
        }
        let p = pos[row0] as usize;
        if p == geo.ctl(ctl, g, ctl::SOT_INDEX) as usize {
            // SAFETY: every thread of the block takes this branch (block-uniform values).
            let prob = unsafe { no_speech_prob(row, v, no_speech as usize, f16, scratch) };
            if tid == 0 {
                // SAFETY: `row0 < R`; only this block writes it.
                unsafe { *nsp.as_mut_ptr().add(row0) = prob };
            }
        }
        if p + 1 < plen0 {
            return;
        }
        0
    } else {
        let fr = flags[r];
        if fr & flag::ACTIVE == 0 || fr & flag::DONE != 0 {
            return;
        }
        (pos[r] as usize + 1)
            .saturating_sub(plen0)
            .min(MAX_POSITIONS)
    };
    let mut j = tid;
    while j < gen_len {
        // SAFETY: `j < gen_len <= MAX_POSITIONS`.
        unsafe { *gen_ptr.add(j) = geo.token_at(tok, hist, r, plen0 + j) };
        j += threads;
    }
    if f16 {
        let mut i = tid;
        while i < v {
            // SAFETY: `i < V`, this thread's element.
            unsafe { *row.add(i) = round_to(*row.add(i), true) };
            i += threads;
        }
    }
    thread::sync_threads();
    // SAFETY: `GEN[..gen_len]` was written before the barrier above.
    let generated = |j: usize| unsafe { *gen_ptr.add(j) };
    let penalty = f32::from_bits(geo.ctl(ctl, g, ctl::REPETITION_PENALTY));
    if penalty != 1.0 && gen_len > 0 {
        let penalty = round_to(penalty, f16);
        let mut j = tid;
        while j < gen_len {
            let id = generated(j) as usize;
            // SAFETY: `j < MAX_POSITIONS`; `id < V` is checked.
            unsafe { *orig.add(j) = if id < v { *row.add(id) } else { 0.0 } };
            j += threads;
        }
        thread::sync_threads();
        let mut j = tid;
        while j < gen_len {
            let id = generated(j) as usize;
            if id < v {
                // SAFETY: as above. Repeated ids write the same value: each reads the original.
                unsafe { *row.add(id) = round_to(penalised(*orig.add(j), penalty), f16) };
            }
            j += threads;
        }
        thread::sync_threads();
    }
    let off = disabled(f16);
    let ban = |id: usize| {
        if id < v {
            // SAFETY: `id < V`; bans write one value, so concurrent writes to an id agree.
            unsafe { *row.add(id) = off };
        }
    };
    let ban_range = |start: u32, end: u32| {
        let mut i = start as usize + tid;
        while i < (end as usize).min(v) {
            ban(i);
            i += threads;
        }
    };
    let mut s = tid;
    while s < gen_len {
        if let Some(id) = ngram_ban(gen_len, ngram as usize, s, generated) {
            ban(id as usize);
        }
        s += threads;
    }
    let mut i = tid;
    while i < suppress.len() {
        ban(suppress[i] as usize);
        i += threads;
    }
    if gen_len == 0 {
        let mut i = tid;
        while i < suppress_begin.len() {
            ban(suppress_begin[i] as usize);
            i += threads;
        }
    }
    if f0 & flag::TIMESTAMPS == 0 {
        return;
    }
    let special = Special {
        eot,
        no_speech,
        no_timestamps,
        timestamp_begin: no_timestamps + 1,
        timestamp_end: v as u32 - 1,
    };
    let mut latest = -1.0f32;
    let mut j = tid;
    while j < gen_len {
        if generated(j) >= special.timestamp_begin {
            latest = latest.max(j as f32);
        }
        j += threads;
    }
    // SAFETY: every thread reaches this call; positions are below 2^24, exact in f32.
    let latest = unsafe { block_max(latest, scratch) };
    let previous = (latest >= 0.0).then(|| generated(latest as usize));
    let (last, penultimate) = match gen_len {
        0 => (0, 0),
        1 => (generated(0), generated(0)),
        n => (generated(n - 1), generated(n - 2)),
    };
    let max_initial = geo.ctl(ctl, g, ctl::MAX_INITIAL_TIMESTAMP);
    let plan = timestamp_plan(special, gen_len, last, penultimate, previous, max_initial);
    let mut b = 0;
    while b < plan.count {
        ban_range(plan.bans[b].0, plan.bans[b].1);
        b += 1;
    }
    if !plan.check_mass {
        return;
    }
    thread::sync_threads();
    // SAFETY: every thread reaches it; the row's bans were written before the barrier.
    let shift = unsafe { log_softmax_shift(row, v, scratch) };
    let split = special.timestamp_begin as usize;
    let (mut text_max, mut ts_max) = (f32::NEG_INFINITY, f32::NEG_INFINITY);
    let mut i = tid;
    while i < v {
        // SAFETY: `i < V`.
        let lp = round_to(unsafe { *row.add(i) } + shift, f16);
        if i < split {
            text_max = text_max.max(lp);
        } else {
            ts_max = ts_max.max(lp);
        }
        i += threads;
    }
    // SAFETY: every thread reaches these calls.
    let (text_max, ts_max) = unsafe { (block_max(text_max, scratch), block_max(ts_max, scratch)) };
    let mut sum = 0.0f32;
    let mut i = split + tid;
    while i < v {
        // SAFETY: `i < V`.
        sum += (round_to(unsafe { *row.add(i) } + shift, f16) - ts_max).exp();
        i += threads;
    }
    // SAFETY: as above.
    let ts_sum = unsafe { block_sum(sum, scratch) };
    if timestamp_mass_wins(text_max, ts_max, ts_sum) {
        ban_range(0, special.timestamp_begin);
    }
}

/// The softmax of the rounded raw logits read at `<|nospeech|>`, as the reference's
/// `no_speech_prob`: `round(exp(x - max) · (1 / Σ exp(x - max)))`.
///
/// # Safety
///
/// Every thread of the block calls it; `row` holds `n > no_speech` values; `scratch` is the
/// block's reduction scratch.
#[inline(always)]
unsafe fn no_speech_prob(
    row: *const f32,
    n: usize,
    no_speech: usize,
    f16: bool,
    scratch: *mut f32,
) -> f32 {
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let mut local = f32::NEG_INFINITY;
    let mut i = tid;
    while i < n {
        // SAFETY: `i < n`.
        local = local.max(round_to(unsafe { *row.add(i) }, f16));
        i += threads;
    }
    // SAFETY: every thread reaches it.
    let max = unsafe { block_max(local, scratch) };
    let mut sum = 0.0f32;
    let mut i = tid;
    while i < n {
        // SAFETY: as above.
        sum += (round_to(unsafe { *row.add(i) }, f16) - max).exp();
        i += threads;
    }
    // SAFETY: as above.
    let total = unsafe { block_sum(sum, scratch) };
    // SAFETY: `no_speech < n`, checked by the launcher.
    let x = round_to(unsafe { *row.add(no_speech) }, f16);
    round_to((x - max).exp() * (1.0 / total), f16)
}
