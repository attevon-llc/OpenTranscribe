//! One window's beam search, step by step, as CTranslate2 4.8.4 runs it
//! (`BeamSearch::search`, `src/decoding.cc:425-720`).
//!
//! The rules a device kernel must reproduce, all pinned by tests:
//!
//! - **Step 0 expands only the first beam** (`:451-455`): the window starts with one row.
//! - Each step takes the top `2W` candidates over `W × vocabulary`, by cumulative score; equal
//!   scores go to the lower flat index (beam-major), a choice upstream leaves unspecified.
//! - Of the first `W` candidates, an end token (or any token at the last step) registers a
//!   finished hypothesis, and its slot is refilled with the next candidate from `W..2W` that is
//!   not an end token. **When none is left, the end-token candidate stays alive** and keeps
//!   decoding (`:616-648`).
//! - A window ends at its last step; or, when the length penalty is 0, once the top candidate
//!   has finished and enough hypotheses exist (early exit); otherwise once
//!   `round(W × patience)` hypotheses have finished (`:651-657`). Several can finish in one
//!   step, so more than that may be kept before selection.
//! - Cumulative scores are added in the arithmetic's type: FP16 on the GPU baseline.

use super::Arithmetic;
use crate::search::finish::{Hypothesis, finalize};

/// Fixed parameters of one window's beam search.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BeamParams {
    /// Beam width `W`.
    pub width: usize,
    /// Finished candidates that end the window, `round(W × patience)` (`:355-357`).
    pub max_candidates: usize,
    /// Length penalty as CTranslate2 receives it.
    pub length_penalty: f32,
    /// Hypotheses returned.
    pub num_hypotheses: usize,
    /// Decoding steps allowed (see [`crate::search::step_limit`]).
    pub step_limit: usize,
    /// The end token.
    pub eot: u32,
    /// Score arithmetic.
    pub arithmetic: Arithmetic,
}

impl BeamParams {
    /// `get_max_candidates`: `std::round(float(beam_size) * patience)`, half away from zero.
    #[must_use]
    pub fn max_candidates(width: usize, patience: f32) -> usize {
        #[expect(
            clippy::cast_precision_loss,
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "beam widths are at most 8 and patience is positive, as upstream"
        )]
        let candidates = (width as f32 * patience).round() as usize;
        candidates
    }
}

/// One alive beam: the tokens generated so far (an end token may sit inside, see the module
/// docs) and its cumulative log probability.
#[derive(Debug, Clone, PartialEq)]
pub struct Beam {
    /// Generated tokens, without the prompt.
    pub tokens: Vec<u32>,
    /// Cumulative log probability.
    pub score: f32,
}

/// One candidate of a step: extend alive beam `beam` with `token`, reaching cumulative `score`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Candidate {
    /// Index of the alive beam it extends.
    pub beam: usize,
    /// The token it appends.
    pub token: u32,
    /// Cumulative log probability after the token, in the arithmetic's type.
    pub score: f32,
}

/// A hypothesis that finished in a step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Finished {
    /// Which of the first `W` candidates it was (`0` is the top one).
    pub slot: usize,
    /// The alive beam whose tokens it continues.
    pub beam: usize,
    /// The token kept after the beam's tokens: `None` for an end token, `Some` for a candidate
    /// that ends only because the step limit is reached.
    pub token: Option<u32>,
    /// Cumulative log probability, end token included.
    pub score: f32,
}

/// What a window's search has counted so far: the state a device keeps per group.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(crate) struct BeamCounters {
    /// Steps taken (the number of tokens every alive beam holds).
    pub step: usize,
    /// Hypotheses finished so far.
    pub finished: usize,
    /// Whether a top candidate (slot 0) has finished.
    pub top_beam_finished: bool,
}

/// What one step decides, before it is written to any storage. The host reference
/// ([`BeamGroup`]) applies it to token vectors, the decode lane to its history table.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct BeamStep {
    /// Hypotheses that finished in this step, in the order they are registered.
    pub finished: Vec<Finished>,
    /// The next alive beams in order: `W` of them, or none once the window is done.
    pub next: Vec<Candidate>,
    /// Whether the window has finished.
    pub done: bool,
}

/// One step of one window's beam search. `scores[b]` is alive beam `b`'s cumulative score and
/// `log_probs[b]` its processed log-softmax; `counters` is advanced.
#[must_use]
pub(crate) fn beam_step(
    params: &BeamParams,
    counters: &mut BeamCounters,
    scores: &[f32],
    log_probs: &[Vec<f32>],
) -> BeamStep {
    let p = params;
    let candidates = top_candidates(p, scores, log_probs);
    let is_last_step = counters.step + 1 == p.step_limit;
    let mut next = Vec::with_capacity(p.width);
    let mut finished = Vec::new();
    let mut secondary = p.width;
    for (k, candidate) in candidates.iter().take(p.width).enumerate() {
        let mut chosen = *candidate;
        let is_eot = candidate.token == p.eot;
        if is_eot || is_last_step {
            if k == 0 {
                counters.top_beam_finished = true;
            }
            finished.push(Finished {
                slot: k,
                beam: candidate.beam,
                token: (!is_eot).then_some(candidate.token),
                score: candidate.score,
            });
            if let Some(j) = (secondary..candidates.len()).find(|j| candidates[*j].token != p.eot) {
                chosen = candidates[j];
                secondary = j + 1;
            }
        }
        next.push(chosen);
    }
    counters.finished += finished.len();
    let done = is_last_step
        || if p.length_penalty == 0.0 {
            counters.top_beam_finished && counters.finished >= p.num_hypotheses
        } else {
            counters.finished >= p.max_candidates
        };
    if done {
        next.clear();
    } else {
        counters.step += 1;
    }
    BeamStep {
        finished,
        next,
        done,
    }
}

/// The best `2W` candidates over every alive beam (only one beam exists at step 0).
fn top_candidates(p: &BeamParams, scores: &[f32], log_probs: &[Vec<f32>]) -> Vec<Candidate> {
    let wanted = 2 * p.width;
    let mut top: Vec<Candidate> = Vec::with_capacity(wanted + 1);
    for (beam, (alive, row)) in scores.iter().zip(log_probs).enumerate() {
        for (token, lp) in (0u32..).zip(row) {
            let score = p.arithmetic.round(alive + lp);
            // Scanning in flat-index order and inserting after equal scores keeps ties on
            // the lower flat index.
            let at = top.partition_point(|c| c.score >= score);
            if at < wanted {
                top.insert(at, Candidate { beam, token, score });
                top.truncate(wanted);
            }
        }
    }
    top
}

/// The search state of one window.
#[derive(Debug, Clone)]
pub struct BeamGroup {
    params: BeamParams,
    alive: Vec<Beam>,
    finished: Vec<Hypothesis>,
    counters: BeamCounters,
    result: Option<Vec<Hypothesis>>,
}

impl BeamGroup {
    /// A window before its first step: one empty beam.
    #[must_use]
    pub fn new(params: BeamParams) -> Self {
        Self {
            params,
            alive: vec![Beam {
                tokens: Vec::new(),
                score: 0.0,
            }],
            finished: Vec::new(),
            counters: BeamCounters::default(),
            result: None,
        }
    }

    /// The beams whose next-token log probabilities the next [`Self::advance`] needs, in order.
    #[must_use]
    pub fn alive(&self) -> &[Beam] {
        &self.alive
    }

    /// The selected hypotheses once the window has finished.
    #[must_use]
    pub(crate) fn result(&self) -> Option<&[Hypothesis]> {
        self.result.as_deref()
    }

    /// One step. `log_probs[b]` is the processed log-softmax of alive beam `b`.
    ///
    /// Returns whether the window has finished.
    pub fn advance(&mut self, log_probs: &[Vec<f32>]) -> bool {
        if self.result.is_some() {
            return true;
        }
        let p = self.params;
        let scores: Vec<f32> = self.alive.iter().map(|b| b.score).collect();
        let step = beam_step(&p, &mut self.counters, &scores, log_probs);
        for f in &step.finished {
            let mut tokens = self.alive[f.beam].tokens.clone();
            tokens.extend(f.token);
            self.finished.push(Hypothesis {
                tokens,
                score: f.score,
            });
        }
        if step.done {
            let raw = self.finished.drain(..).map(|h| (h.tokens, h.score));
            self.result = Some(finalize(raw, p.length_penalty, p.num_hypotheses));
            return true;
        }
        self.alive = step
            .next
            .iter()
            .map(|c| {
                let mut tokens = self.alive[c.beam].tokens.clone();
                tokens.push(c.token);
                Beam {
                    tokens,
                    score: c.score,
                }
            })
            .collect();
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const EOT: u32 = 0;

    fn params(width: usize, length_penalty: f32) -> BeamParams {
        BeamParams {
            width,
            max_candidates: width,
            length_penalty,
            num_hypotheses: 1,
            step_limit: 10,
            eot: EOT,
            arithmetic: Arithmetic::F32,
        }
    }

    #[test]
    fn patience_rounds_half_away_from_zero() {
        assert_eq!(BeamParams::max_candidates(5, 1.0), 5);
        assert_eq!(BeamParams::max_candidates(5, 1.5), 8);
        assert_eq!(BeamParams::max_candidates(5, 0.5), 3);
        assert_eq!(BeamParams::max_candidates(2, 1.25), 3);
    }

    #[test]
    fn a_finished_top_beam_ends_the_window_early_only_without_length_penalty() {
        // eot is the best candidate at step 0 and is refilled from the secondary candidates.
        let step0 = vec![vec![-0.1, -0.5, -1.0, -2.0]];
        let mut early = BeamGroup::new(params(2, 0.0));
        assert!(early.advance(&step0));
        let mut patient = BeamGroup::new(params(2, 1.0));
        assert!(!patient.advance(&step0));
        let tokens: Vec<&[u32]> = patient
            .alive()
            .iter()
            .map(|b| b.tokens.as_slice())
            .collect();
        assert_eq!(tokens, [&[2][..], &[1][..]]);
    }

    #[test]
    fn equal_scores_go_to_the_lower_flat_index() {
        let mut group = BeamGroup::new(params(1, 1.0));
        assert!(!group.advance(&[vec![-9.0, -1.0, -1.0, -1.0]]));
        assert_eq!(group.alive()[0].tokens, [1]);
        // Step 1 with two alive beams is the same rule across beams: beam-major order.
        let mut group = BeamGroup::new(params(2, 1.0));
        group.advance(&[vec![-9.0, -1.0, -1.0, -5.0]]);
        group.advance(&[vec![-9.0, -1.0, -3.0, -3.0], vec![-9.0, -1.0, -3.0, -3.0]]);
        let tokens: Vec<&[u32]> = group.alive().iter().map(|b| b.tokens.as_slice()).collect();
        assert_eq!(tokens, [&[1, 1][..], &[2, 1][..]]);
    }

    #[test]
    fn fp16_rounds_every_cumulative_score() {
        let mut group = BeamGroup::new(BeamParams {
            arithmetic: Arithmetic::F16,
            ..params(1, 1.0)
        });
        group.advance(&[vec![-9.0, -0.1, -2.0, -3.0]]);
        // -0.1 is not a half; the score kept is its nearest half, -0.0999755859375.
        assert_eq!(group.alive()[0].score, -1638.0 / 16384.0);
    }
}
