// SPDX-License-Identifier: Apache-2.0
//! `wsearch_argmax` and `wsearch_sample`: the rows of greedy and sampled groups choose their
//! next token from the processed logits (kernel inventory rows 20 and 23).
//!
//! Host reference: `ot_whisper::reference::search::greedy` (CTranslate2 `GreedySearch`,
//! `src/decoding.cc:733-945`) and `::sample`. The choice is the first maximum of the
//! log-softmax, `round(x + shift)`, or of its Gumbel-perturbed tempered value; the row's score
//! adds the chosen token's **untempered** log probability in FP32; the end token is not kept but
//! its log probability is scored; a row finishes on the end token or at its last step. mimizuku's
//! `argmax_tok` (`whisper.cu:455-493` at `0a0aced`) is the shape: one block, strided candidates,
//! a block-wide arg-max with ties to the lower id.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use super::block::{block_best, log_softmax_shift, round_to};
use super::lane::{Geometry, ctl, flag, gstate};
use super::pure::philox::{DrawKey, gumbel, tempered, uniform};
use super::pure::rank::{Ranked, best};
use crate::common::MAX_WARPS;

/// The greedy choice of every row of every `MODE_GREEDY` group that chooses in this step, and the
/// prompt advance of those that do not. One block per group, `G` blocks, a multiple of 32
/// threads. `logits` are the rows after `wsearch_rules`.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wsearch_argmax(
    logits: &[f32],
    mut tok: DisjointSlice<i32>,
    mut hist: DisjointSlice<i32>,
    mut pos: DisjointSlice<i32>,
    plen: &[i32],
    mut flags: DisjointSlice<u32>,
    mut score: DisjointSlice<f32>,
    mut len: DisjointSlice<i32>,
    ctl: &[u32],
    mut gstate: DisjointSlice<u32>,
    width: u32,
    positions: u32,
    vocab: u32,
    ctl_words: u32,
    gstate_words: u32,
    eot: u32,
    f16_scores: u32,
) {
    let lane = RowsLane {
        tok: tok.as_mut_ptr(),
        hist: hist.as_mut_ptr(),
        pos: pos.as_mut_ptr(),
        flags: flags.as_mut_ptr(),
        score: score.as_mut_ptr(),
        len: len.as_mut_ptr(),
        gstate: gstate.as_mut_ptr(),
        rows: tok.len() / positions as usize,
    };
    let geo = geometry(&lane, width, positions, vocab, ctl_words, gstate_words);
    // SAFETY: the launcher checks every buffer against the geometry; one block per group.
    unsafe { run(false, logits, plen, ctl, lane, geo, eot, f16_scores != 0) };
}

/// The Gumbel-max draw of every row of every `MODE_SAMPLE` group that chooses in this step, and
/// the prompt advance of those that do not; parameters as [`wsearch_argmax`]. Row `k` of a group
/// draws with key `(seed, window, k)` at its generated step.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wsearch_sample(
    logits: &[f32],
    mut tok: DisjointSlice<i32>,
    mut hist: DisjointSlice<i32>,
    mut pos: DisjointSlice<i32>,
    plen: &[i32],
    mut flags: DisjointSlice<u32>,
    mut score: DisjointSlice<f32>,
    mut len: DisjointSlice<i32>,
    ctl: &[u32],
    mut gstate: DisjointSlice<u32>,
    width: u32,
    positions: u32,
    vocab: u32,
    ctl_words: u32,
    gstate_words: u32,
    eot: u32,
    f16_scores: u32,
) {
    let lane = RowsLane {
        tok: tok.as_mut_ptr(),
        hist: hist.as_mut_ptr(),
        pos: pos.as_mut_ptr(),
        flags: flags.as_mut_ptr(),
        score: score.as_mut_ptr(),
        len: len.as_mut_ptr(),
        gstate: gstate.as_mut_ptr(),
        rows: tok.len() / positions as usize,
    };
    let geo = geometry(&lane, width, positions, vocab, ctl_words, gstate_words);
    // SAFETY: as in `wsearch_argmax`.
    unsafe { run(true, logits, plen, ctl, lane, geo, eot, f16_scores != 0) };
}

/// The row state a choosing kernel writes.
#[derive(Clone, Copy)]
struct RowsLane {
    tok: *mut i32,
    hist: *mut i32,
    pos: *mut i32,
    flags: *mut u32,
    score: *mut f32,
    len: *mut i32,
    gstate: *mut u32,
    rows: usize,
}

#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "the kernels' geometry arguments, passed on as they are"
)]
fn geometry(
    lane: &RowsLane,
    width: u32,
    positions: u32,
    vocab: u32,
    ctl_words: u32,
    gstate_words: u32,
) -> Geometry {
    Geometry {
        width: width as usize,
        positions: positions as usize,
        vocab: vocab as usize,
        rows: lane.rows,
        ctl_words: ctl_words as usize,
        gstate_words: gstate_words as usize,
    }
}

/// One group's step.
///
/// # Safety
///
/// Every thread of the block calls it; the buffers match `geo` (`R × T` tokens and histories,
/// `R × V` logits, `G` records).
#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "inlined into two kernels; it takes their parameters as they are"
)]
unsafe fn run(
    sample: bool,
    logits: &[f32],
    plen: &[i32],
    ctl: &[u32],
    lane: RowsLane,
    geo: Geometry,
    eot: u32,
    f16: bool,
) {
    static mut KEYS: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    static mut IDS: SharedArray<u32, MAX_WARPS> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: raw pointers to this block's shared arrays, used only by the reductions.
    let (keys, ids, scratch) = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut KEYS),
            SharedArray::as_raw_mut_ptr(&raw mut IDS),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        )
    };
    let wanted = if sample {
        ctl::MODE_SAMPLE
    } else {
        ctl::MODE_GREEDY
    };
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let g = thread::blockIdx_x() as usize;
    let (t, row0) = (geo.positions, g * geo.width);
    // SAFETY (this block): every index below is `< R` for rows, `< G` for records, `< T` for
    // positions; the group's rows and record are written by this block only.
    unsafe {
        let f0 = *lane.flags.add(row0);
        if geo.ctl(ctl, g, ctl::MODE) != wanted
            || *lane.gstate.add(geo.gs(g, gstate::STATUS)) == gstate::DONE
            || f0 & flag::ACTIVE == 0
            || f0 & flag::FORCED != 0
        {
            return;
        }
        let plen0 = plen[row0] as usize;
        let used = (geo.ctl(ctl, g, ctl::WIDTH) as usize).min(geo.width);
        let chooser = Chooser {
            sample,
            ctl,
            geo,
            g,
            plen0,
            eot,
            f16,
            step_limit: geo.ctl(ctl, g, ctl::MAX_LENGTH) as usize,
        };
        if *lane.gstate.add(geo.gs(g, gstate::PHASE)) == 0 {
            let p = *lane.pos.add(row0) as usize;
            if p + 1 < plen0 {
                if tid == 0 {
                    *lane.pos.add(row0) = (p + 1) as i32;
                }
                return;
            }
            let row = logits.as_ptr().add(row0 * geo.vocab);
            let shift = log_softmax_shift(row, geo.vocab, scratch);
            let mut k = 1;
            while k < used {
                let r = row0 + k;
                let mut j = tid;
                while j < plen0.min(t) {
                    *lane.hist.add(r * t + j) = *lane.hist.add(row0 * t + j);
                    j += threads;
                }
                if tid == 0 {
                    *lane.pos.add(r) = p as i32;
                    *lane.flags.add(r) = flag::ACTIVE | (f0 & flag::TIMESTAMPS);
                }
                k += 1;
            }
            let mut k = 0;
            while k < used {
                chooser.choose(lane, k, p, row, shift, keys, ids);
                k += 1;
            }
            if tid == 0 {
                *lane.gstate.add(geo.gs(g, gstate::PHASE)) = 1;
            }
        } else {
            let mut k = 0;
            while k < used {
                let r = row0 + k;
                let fr = *lane.flags.add(r);
                if fr & flag::ACTIVE != 0 && fr & flag::DONE == 0 {
                    let p = *lane.pos.add(r) as usize;
                    let row = logits.as_ptr().add(r * geo.vocab);
                    let shift = log_softmax_shift(row, geo.vocab, scratch);
                    chooser.choose(lane, k, p, row, shift, keys, ids);
                }
                thread::sync_threads();
                k += 1;
            }
        }
        thread::sync_threads();
        if tid == 0 {
            let mut all_done = true;
            let mut k = 0;
            while k < used {
                all_done &= *lane.flags.add(row0 + k) & flag::DONE != 0;
                k += 1;
            }
            if all_done {
                *lane.gstate.add(geo.gs(g, gstate::STATUS)) = gstate::DONE;
            }
        }
    }
}

/// What one group's rows choose with.
#[derive(Clone, Copy)]
struct Chooser<'a> {
    sample: bool,
    ctl: &'a [u32],
    geo: Geometry,
    g: usize,
    plen0: usize,
    eot: u32,
    f16: bool,
    step_limit: usize,
}

impl Chooser<'_> {
    /// Row `k` of the group chooses at position `p` from the processed `row` with log-softmax
    /// `shift`, and its state is written (the host lane's `row_decide`).
    ///
    /// # Safety
    ///
    /// As [`run`]; `row` holds `V` values.
    #[inline(always)]
    #[expect(
        clippy::too_many_arguments,
        reason = "inlined; shared-memory pointers cannot travel in a struct"
    )]
    unsafe fn choose(
        &self,
        lane: RowsLane,
        k: usize,
        p: usize,
        row: *const f32,
        shift: f32,
        keys: *mut f32,
        ids: *mut u32,
    ) {
        let (tid, threads) = (
            thread::threadIdx_x() as usize,
            thread::blockDim_x() as usize,
        );
        let (v, f16) = (self.geo.vocab, self.f16);
        let step = (p + 1).saturating_sub(self.plen0);
        let mut local = Ranked::EMPTY;
        if self.sample {
            let geo = self.geo;
            let key = DrawKey {
                seed_lo: geo.ctl(self.ctl, self.g, ctl::SEED_LO),
                seed_hi: geo.ctl(self.ctl, self.g, ctl::SEED_HI),
                window: geo.ctl(self.ctl, self.g, ctl::WINDOW),
                row: k as u32,
            };
            let temperature = f32::from_bits(geo.ctl(self.ctl, self.g, ctl::TEMPERATURE));
            let inverse = round_to(1.0 / temperature, f16);
            let mut block = tid;
            while block * 4 < v {
                let words = key.words(step as u32, block as u32);
                let mut q = 0;
                while q < 4 && block * 4 + q < v {
                    let i = block * 4 + q;
                    // SAFETY: `i < V`.
                    let lp = round_to(unsafe { *row.add(i) } + shift, f16);
                    let value =
                        tempered(lp, inverse, gumbel(uniform(words[q])), |x| round_to(x, f16));
                    local = best(
                        local,
                        Ranked {
                            key: value,
                            id: i as u32,
                        },
                    );
                    q += 1;
                }
                block += threads;
            }
        } else {
            let mut i = tid;
            while i < v {
                // SAFETY: `i < V`.
                let lp = round_to(unsafe { *row.add(i) } + shift, f16);
                local = best(
                    local,
                    Ranked {
                        key: lp,
                        id: i as u32,
                    },
                );
                i += threads;
            }
        }
        // SAFETY: every thread of the block reaches it (block-uniform control flow).
        let token = unsafe { block_best(local, keys, ids) }.id;
        if tid != 0 {
            return;
        }
        let (t, r) = (self.geo.positions, self.g * self.geo.width + k);
        // SAFETY: `token < V`, `r < R`, `p + 1 < T` is checked; this block owns row `r`.
        unsafe {
            let lp = round_to(*row.add(token as usize) + shift, f16);
            *lane.score.add(r) += lp;
            if token != self.eot && p + 1 < t {
                *lane.tok.add(r * t + p + 1) = token as i32;
                *lane.hist.add(r * t + p + 1) = r as i32;
                *lane.len.add(r) += 1;
            }
            if token == self.eot || step + 1 >= self.step_limit || p + 2 >= t {
                *lane.flags.add(r) |= flag::DONE;
            } else {
                *lane.pos.add(r) = (p + 1) as i32;
            }
        }
    }
}
