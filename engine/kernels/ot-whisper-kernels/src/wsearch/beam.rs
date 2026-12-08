// SPDX-License-Identifier: Apache-2.0
//! Device beam search: `wsearch_logsoftmax_topk` ranks each alive beam's candidates,
//! `wsearch_beam_apply` decides the group's step and writes it to the history table (WN plan
//! section 2.4, rows 21 and 22; WN-5, WN-6).
//!
//! Host reference: `ot_whisper::reference::search::beam` (LN-C3; CTranslate2
//! `src/decoding.cc:425-720`). A row's candidate key is its cumulative score after the token,
//! `round(score + round(x + shift))`, so the per-row top `2W` by key with ties to the lower token,
//! merged with ties to the lower beam, is the reference's top `2W` over the flat
//! `beam × vocabulary` index. The decision is [`super::pure::beam`]; a reorder copies history
//! rows (positions `0 ..= p`, read into shared memory before any row is written), never a cache;
//! a finished hypothesis is stored as a snapshot of its history row.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread, warp};

use super::block::{log_softmax_shift, round_to, strided, warp_best};
use super::lane::{Geometry, MAX_POSITIONS, ctl, flag, gstate};
use super::pure::beam::{BeamParams, Counters, MAX_WIDTH, NO_TOKEN, Store, decide, merge, store};
use super::pure::rank::{MAX_K, Ranked, insert};
use crate::common::MAX_WARPS;

/// Threads per block of [`wsearch_logsoftmax_topk`]: the launcher's block size, which the
/// log-softmax shift's summation order depends on; each thread keeps a sorted list of up to
/// [`MAX_K`] candidates.
pub const TOPK_THREADS: usize = 256;

/// The top `2W` candidates of every alive beam of every `MODE_BEAM` group that chooses in this
/// step: `cand_score[r][..2W]` (cumulative scores) and `cand_token[r][..2W]`, best first, ties
/// to the lower token; `[R][MAX_K]` each. One block per row, `R` blocks, [`TOPK_THREADS`]
/// threads. `logits` are the rows after `wsearch_rules`.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wsearch_logsoftmax_topk(
    logits: &[f32],
    pos: &[i32],
    plen: &[i32],
    flags: &[u32],
    score: &[f32],
    ctl: &[u32],
    gstate: &[u32],
    mut cand_score: DisjointSlice<f32>,
    mut cand_token: DisjointSlice<u32>,
    width: u32,
    vocab: u32,
    ctl_words: u32,
    gstate_words: u32,
    f16_scores: u32,
) {
    static mut WARP_KEYS: SharedArray<f32, { MAX_WARPS * MAX_K }> = SharedArray::UNINIT;
    static mut WARP_IDS: SharedArray<u32, { MAX_WARPS * MAX_K }> = SharedArray::UNINIT;
    static mut KEYS: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: raw pointers to this block's shared arrays; each use is fenced by barriers.
    let (warp_keys, warp_ids, keys) = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut WARP_KEYS),
            SharedArray::as_raw_mut_ptr(&raw mut WARP_IDS),
            SharedArray::as_raw_mut_ptr(&raw mut KEYS),
        )
    };
    let geo = Geometry {
        width: width as usize,
        positions: 0,
        vocab: vocab as usize,
        rows: pos.len(),
        ctl_words: ctl_words as usize,
        gstate_words: gstate_words as usize,
    };
    let f16 = f16_scores != 0;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    if threads > TOPK_THREADS {
        return;
    }
    let r = thread::blockIdx_x() as usize;
    let (g, k) = (r / geo.width, r % geo.width);
    let row0 = g * geo.width;
    let f0 = flags[row0];
    if geo.ctl(ctl, g, ctl::MODE) != ctl::MODE_BEAM
        || gstate[geo.gs(g, gstate::STATUS)] == gstate::DONE
        || f0 & flag::ACTIVE == 0
        || f0 & flag::FORCED != 0
    {
        return;
    }
    let base = if gstate[geo.gs(g, gstate::PHASE)] == 0 {
        if k != 0 || (pos[row0] + 1) < plen[row0] {
            return;
        }
        0.0
    } else {
        if flags[r] & flag::ACTIVE == 0 || flags[r] & flag::DONE != 0 {
            return;
        }
        score[r]
    };
    let wanted = 2 * (geo.ctl(ctl, g, ctl::WIDTH) as usize).clamp(1, MAX_WIDTH.min(geo.width));
    let row = logits[r * geo.vocab..].as_ptr();
    // SAFETY: every thread of the block takes this path (block-uniform values).
    unsafe {
        let shift = log_softmax_shift(row, geo.vocab, keys);
        let mut list = [Ranked::EMPTY; MAX_K];
        let mut len = 0;
        strided(row, 0, geo.vocab, |i, x| {
            let key = round_to(base + round_to(x + shift, f16), f16);
            len = insert(&mut list, len, wanted, Ranked { key, id: i as u32 });
        });
        // Each warp's best `wanted`, merged from its lanes' lists by shuffles alone, then the
        // block's from the warps' lists by the first warp. The order (key, then the lower id) is
        // total over distinct ids, so this is the same list a block-wide merge finds, with no
        // block barrier per round (FU-20b: those rounds were a third of the kernel).
        let (warp_index, lane) = (tid / 32, warp::lane_id() as usize);
        let mut head = 0;
        let mut n = 0;
        while n < wanted {
            let c = if head < len { list[head] } else { Ranked::EMPTY };
            let w = warp_best(c);
            if head < len && c.id == w.id {
                head += 1;
            }
            if lane == 0 {
                *warp_keys.add(warp_index * MAX_K + n) = w.key;
                *warp_ids.add(warp_index * MAX_K + n) = w.id;
            }
            n += 1;
        }
        thread::sync_threads();
        if warp_index == 0 {
            let warps = threads / 32;
            let mut head = 0;
            let mut n = 0;
            while n < wanted {
                let c = if lane < warps && head < wanted {
                    Ranked {
                        key: *warp_keys.add(lane * MAX_K + head),
                        id: *warp_ids.add(lane * MAX_K + head),
                    }
                } else {
                    Ranked::EMPTY
                };
                let w = warp_best(c);
                if lane < warps && head < wanted && c.id == w.id {
                    head += 1;
                }
                if lane == 0 {
                    *cand_score.as_mut_ptr().add(r * MAX_K + n) = w.key;
                    *cand_token.as_mut_ptr().add(r * MAX_K + n) = w.id;
                }
                n += 1;
            }
        }
    }
}

/// One beam step of every `MODE_BEAM` group that chooses in this step, and the prompt advance of
/// those that do not: finished hypotheses into `fin_*` (`F = fin_slots` per group), the next
/// beams into the rows, the counters into `gstate`. One block per group, `G` blocks, a multiple
/// of 32 threads; reads the candidates of [`wsearch_logsoftmax_topk`].
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wsearch_beam_apply(
    cand_score: &[f32],
    cand_token: &[u32],
    mut tok: DisjointSlice<i32>,
    mut hist: DisjointSlice<i32>,
    mut pos: DisjointSlice<i32>,
    mut plen: DisjointSlice<i32>,
    mut flags: DisjointSlice<u32>,
    mut score: DisjointSlice<f32>,
    mut len: DisjointSlice<i32>,
    ctl: &[u32],
    mut gstate: DisjointSlice<u32>,
    mut fin_score: DisjointSlice<f32>,
    mut fin_len: DisjointSlice<i32>,
    mut fin_hist: DisjointSlice<i32>,
    width: u32,
    positions: u32,
    ctl_words: u32,
    gstate_words: u32,
    fin_slots: u32,
    eot: u32,
) {
    static mut SNAP: SharedArray<i32, { MAX_WIDTH * MAX_POSITIONS }> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to this block's shared array; fenced by barriers.
    let snap = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SNAP) };
    let t = positions as usize;
    let geo = Geometry {
        width: width as usize,
        positions: t,
        vocab: 0,
        rows: tok.len() / t,
        ctl_words: ctl_words as usize,
        gstate_words: gstate_words as usize,
    };
    let cap = fin_slots as usize;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let g = thread::blockIdx_x() as usize;
    let row0 = g * geo.width;
    let (tok, hist, pos, plen, flags) = (
        tok.as_mut_ptr(),
        hist.as_mut_ptr(),
        pos.as_mut_ptr(),
        plen.as_mut_ptr(),
        flags.as_mut_ptr(),
    );
    let (score, len, gs) = (score.as_mut_ptr(), len.as_mut_ptr(), gstate.as_mut_ptr());
    let (fin_score, fin_len, fin_hist) = (
        fin_score.as_mut_ptr(),
        fin_len.as_mut_ptr(),
        fin_hist.as_mut_ptr(),
    );
    // SAFETY (this block): rows `< R`, records `< G`, positions `< T <= MAX_POSITIONS`, finished
    // slots `< F`, all checked by the launcher; the group's rows, record and slots are written by
    // this block only, and every thread reads what it needs before the barrier that precedes the
    // first write.
    unsafe {
        let f0 = *flags.add(row0);
        if geo.ctl(ctl, g, ctl::MODE) != ctl::MODE_BEAM
            || *gs.add(geo.gs(g, gstate::STATUS)) == gstate::DONE
            || f0 & flag::ACTIVE == 0
            || f0 & flag::FORCED != 0
        {
            return;
        }
        let plen0 = *plen.add(row0) as usize;
        let p = *pos.add(row0) as usize;
        let phase = *gs.add(geo.gs(g, gstate::PHASE));
        if phase == 0 && p + 1 < plen0 {
            if tid == 0 {
                *pos.add(row0) = (p + 1) as i32;
            }
            return;
        }
        if p + 1 >= t {
            // The step limit ends every window before its last position; a row that got here
            // anyway ends its group rather than leave it running forever.
            if tid == 0 {
                *gs.add(geo.gs(g, gstate::STATUS)) = gstate::DONE;
                let mut k = 0;
                while k < geo.width {
                    *flags.add(row0 + k) |= flag::DONE;
                    k += 1;
                }
            }
            return;
        }
        let used = (geo.ctl(ctl, g, ctl::WIDTH) as usize).clamp(1, MAX_WIDTH.min(geo.width));
        let beams = if phase == 0 { 1 } else { used };
        let params = BeamParams {
            width: used,
            candidates: geo.ctl(ctl, g, ctl::CANDIDATES),
            num_hypotheses: geo.ctl(ctl, g, ctl::NUM_HYPOTHESES),
            step_limit: geo.ctl(ctl, g, ctl::MAX_LENGTH),
            eot,
            early_exit: f32::from_bits(geo.ctl(ctl, g, ctl::LENGTH_PENALTY)) == 0.0,
        };
        let mut counters = Counters {
            finished: *gs.add(geo.gs(g, gstate::FINISHED)),
            top_finished: *gs.add(geo.gs(g, gstate::TOP_FINISHED)) != 0,
        };
        let mut stored = *gs.add(geo.gs(g, gstate::STORED)) as usize;
        // Every thread takes the same small decision, so none waits on a broadcast.
        let cands = merge(beams, 2 * used, |b, i| Ranked {
            key: cand_score[(row0 + b) * MAX_K + i],
            id: cand_token[(row0 + b) * MAX_K + i],
        });
        let step = (p + 1 - plen0) as u32;
        let d = decide(&params, &mut counters, step, &cands);
        let mut j = tid;
        while j < beams * (p + 1) {
            let (b, q) = (j / (p + 1), j % (p + 1));
            *snap.add(b * MAX_POSITIONS + q) = *hist.add((row0 + b) * t + q);
            j += threads;
        }
        thread::sync_threads();
        let mut f = 0;
        while f < d.n_finished {
            let fin = d.finished[f];
            let base = g * cap;
            let kept = core::slice::from_raw_parts(fin_score.add(base), stored.min(cap));
            let slot = match store(kept, cap, fin.score, params.early_exit) {
                Store::Append(slot) => {
                    stored += 1;
                    Some(slot)
                }
                Store::Replace(worst) => {
                    thread::sync_threads();
                    let mut s = worst;
                    while s + 1 < cap {
                        let mut j = tid;
                        while j < t {
                            *fin_hist.add((base + s) * t + j) =
                                *fin_hist.add((base + s + 1) * t + j);
                            j += threads;
                        }
                        if tid == 0 {
                            *fin_score.add(base + s) = *fin_score.add(base + s + 1);
                            *fin_len.add(base + s) = *fin_len.add(base + s + 1);
                        }
                        thread::sync_threads();
                        s += 1;
                    }
                    Some(cap - 1)
                }
                Store::Drop => None,
            };
            if let Some(slot) = slot {
                let own = (row0 + fin.slot as usize) as i32;
                let kept_len = p + 1 + usize::from(fin.token != NO_TOKEN);
                let mut j = tid;
                while j < t {
                    *fin_hist.add((base + slot) * t + j) = if j <= p {
                        *snap.add(fin.beam as usize * MAX_POSITIONS + j)
                    } else if j == p + 1 && fin.token != NO_TOKEN {
                        own
                    } else {
                        -1
                    };
                    j += threads;
                }
                if tid == 0 {
                    *fin_score.add(base + slot) = fin.score;
                    *fin_len.add(base + slot) = (kept_len - plen0) as i32;
                    if fin.token != NO_TOKEN {
                        *tok.add(own as usize * t + p + 1) = fin.token as i32;
                    }
                }
            }
            thread::sync_threads();
            f += 1;
        }
        if tid == 0 {
            *gs.add(geo.gs(g, gstate::FINISHED)) = counters.finished;
            *gs.add(geo.gs(g, gstate::TOP_FINISHED)) = u32::from(counters.top_finished);
            *gs.add(geo.gs(g, gstate::STORED)) = stored as u32;
            *gs.add(geo.gs(g, gstate::PHASE)) = 1;
        }
        if d.done {
            if tid == 0 {
                *gs.add(geo.gs(g, gstate::STATUS)) = gstate::DONE;
                let mut k = 0;
                while k < used {
                    *flags.add(row0 + k) |= flag::DONE;
                    k += 1;
                }
            }
            return;
        }
        let row_flags = flag::ACTIVE | (f0 & flag::TIMESTAMPS);
        let mut k = 0;
        while k < used {
            let (r, c) = (row0 + k, d.next[k]);
            let mut j = tid;
            while j <= p {
                *hist.add(r * t + j) = *snap.add(c.beam as usize * MAX_POSITIONS + j);
                j += threads;
            }
            if tid == 0 {
                *hist.add(r * t + p + 1) = r as i32;
                *tok.add(r * t + p + 1) = c.token as i32;
                *score.add(r) = c.score;
                *pos.add(r) = (p + 1) as i32;
                *len.add(r) = (p + 2 - plen0) as i32;
                *plen.add(r) = plen0 as i32;
                *flags.add(r) = row_flags;
            }
            k += 1;
        }
    }
}
