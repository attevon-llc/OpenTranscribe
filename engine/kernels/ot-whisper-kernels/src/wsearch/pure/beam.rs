// SPDX-License-Identifier: Apache-2.0
//! The decision of `wsearch_beam_apply`: one step of one window's beam search, as CTranslate2
//! 4.8.4's `BeamSearch::search` takes it (`src/decoding.cc:425-720`) and
//! `ot_whisper::reference::search::beam` states it:
//!
//! - the top `2W` candidates over every alive beam by cumulative score, ties to the lower flat
//!   index (beam-major); at step 0 only the first beam is alive;
//! - of the first `W`, an end token (or any token at the last step) finishes a hypothesis and its
//!   slot is refilled with the next candidate from `W..2W` that is not an end token; when none
//!   is left the end-token candidate stays alive;
//! - the window ends at its last step; with a length penalty of 0 once the top candidate has
//!   finished and `num_hypotheses` exist; otherwise once `round(W × patience)` have finished.
//!
//! The kernel's first thread runs [`merge`] and [`decide`]; the copies they imply are spread over
//! the block. [`store`] places a finished hypothesis in the group's `C + W - 1` slots.

use super::rank::{MAX_K, Ranked};

/// The widest beam the device supports.
pub const MAX_WIDTH: usize = 8;

/// One candidate: extend alive beam `beam` with `token`, reaching cumulative `score`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Cand {
    /// Cumulative score after the token, in the arithmetic's type.
    pub score: f32,
    /// The alive beam it extends.
    pub beam: u32,
    /// The token.
    pub token: u32,
}

/// Ranks `a` before `b` in flat order: higher score, then lower beam, then lower token.
#[inline(always)]
fn flat_before(a: Cand, b: Cand) -> bool {
    a.score > b.score
        || (a.score == b.score && (a.beam < b.beam || (a.beam == b.beam && a.token < b.token)))
}

/// Merges the per-beam top lists into the top `k` candidates of the step. `list(b, i)` is entry
/// `i` of beam `b`'s list, best first by [`super::rank::before`], `k` entries long.
#[inline(always)]
pub fn merge(beams: usize, k: usize, list: impl Fn(usize, usize) -> Ranked) -> [Cand; MAX_K] {
    let mut out = [Cand {
        score: f32::NEG_INFINITY,
        beam: 0,
        token: u32::MAX,
    }; MAX_K];
    let mut heads = [0usize; MAX_WIDTH];
    let mut n = 0;
    while n < k {
        let mut chosen: Option<Cand> = None;
        let mut b = 0;
        while b < beams {
            if heads[b] < k {
                let r = list(b, heads[b]);
                let c = Cand {
                    score: r.key,
                    beam: b as u32,
                    token: r.id,
                };
                chosen = match chosen {
                    Some(best) if !flat_before(c, best) => Some(best),
                    _ => Some(c),
                };
            }
            b += 1;
        }
        let Some(c) = chosen else { break };
        heads[c.beam as usize] += 1;
        out[n] = c;
        n += 1;
    }
    out
}

/// The fixed parameters of a group's search (its `ctl` record).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BeamParams {
    /// Beam width `W`.
    pub width: usize,
    /// Finished candidates that end the window, `round(W × patience)`.
    pub candidates: u32,
    /// Hypotheses returned.
    pub num_hypotheses: u32,
    /// Decoding steps allowed.
    pub step_limit: u32,
    /// The end token.
    pub eot: u32,
    /// Whether the length penalty is 0, which ends a window early (`:651-657`).
    pub early_exit: bool,
}

/// What a group has counted so far (its `gstate` record).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Counters {
    /// Hypotheses finished so far.
    pub finished: u32,
    /// Whether a top candidate (slot 0) has finished.
    pub top_finished: bool,
}

/// The token of a [`Finished`] that ended on an end token, which is not kept.
pub const NO_TOKEN: u32 = u32::MAX;

/// A hypothesis that finished in this step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Finished {
    /// Which of the first `W` candidates it was.
    pub slot: u32,
    /// The alive beam it continues.
    pub beam: u32,
    /// The token kept after the beam's tokens, or [`NO_TOKEN`] for an end token.
    pub token: u32,
    /// Cumulative score, end token included.
    pub score: f32,
}

/// One step's decision.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Decision {
    /// Hypotheses that finished, in registration order; the first `n_finished` are used.
    pub finished: [Finished; MAX_WIDTH],
    /// Finished entries used.
    pub n_finished: usize,
    /// The next alive beams, `W` of them unless `done`.
    pub next: [Cand; MAX_WIDTH],
    /// Whether the window has finished.
    pub done: bool,
}

/// Decides one step from the merged candidates (`2W` of them) at generated `step`; advances
/// `counters`.
#[inline(always)]
pub fn decide(
    p: &BeamParams,
    counters: &mut Counters,
    step: u32,
    cands: &[Cand; MAX_K],
) -> Decision {
    let blank = Finished {
        slot: 0,
        beam: 0,
        token: NO_TOKEN,
        score: 0.0,
    };
    let mut d = Decision {
        finished: [blank; MAX_WIDTH],
        n_finished: 0,
        next: [cands[0]; MAX_WIDTH],
        done: false,
    };
    let is_last_step = step + 1 == p.step_limit;
    let wanted = 2 * p.width;
    let mut secondary = p.width;
    let mut k = 0;
    while k < p.width {
        let candidate = cands[k];
        let mut chosen = candidate;
        let is_eot = candidate.token == p.eot;
        if is_eot || is_last_step {
            if k == 0 {
                counters.top_finished = true;
            }
            d.finished[d.n_finished] = Finished {
                slot: k as u32,
                beam: candidate.beam,
                token: if is_eot { NO_TOKEN } else { candidate.token },
                score: candidate.score,
            };
            d.n_finished += 1;
            let mut j = secondary;
            while j < wanted {
                if cands[j].token != p.eot {
                    chosen = cands[j];
                    secondary = j + 1;
                    break;
                }
                j += 1;
            }
        }
        d.next[k] = chosen;
        k += 1;
    }
    counters.finished += d.n_finished as u32;
    d.done = is_last_step
        || if p.early_exit {
            counters.top_finished && counters.finished >= p.num_hypotheses
        } else {
            counters.finished >= p.candidates
        };
    d
}

/// Where a finished hypothesis goes in a group's store of `cap = C + W - 1` slots.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Store {
    /// Into the next free slot.
    Append(usize),
    /// The store is full: slots `worst + 1 ..` move down one and the hypothesis takes the last.
    Replace(usize),
    /// The store is full and the hypothesis is no better than the worst kept one.
    Drop,
}

/// Places a hypothesis of `score` given the `stored` scores kept so far. The store only fills
/// with a length penalty of 0 (`may_overflow`), where the final score is the raw one: the lowest
/// kept score (the latest among equals) gives way to a better one, so the best `num_hypotheses`
/// and their order are what an unbounded list gives.
#[inline(always)]
pub fn store(scores: &[f32], cap: usize, score: f32, may_overflow: bool) -> Store {
    let stored = scores.len();
    if stored < cap {
        return Store::Append(stored);
    }
    if !may_overflow || cap == 0 {
        return Store::Drop;
    }
    let mut worst = cap - 1;
    let mut j = cap - 1;
    while j > 0 {
        j -= 1;
        if scores[j] < scores[worst] {
            worst = j;
        }
    }
    if score <= scores[worst] {
        Store::Drop
    } else {
        Store::Replace(worst)
    }
}
