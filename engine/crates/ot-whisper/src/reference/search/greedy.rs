//! Rows decoded one token at a time: greedy search and temperature sampling, as CTranslate2's
//! `GreedySearch` runs them (`src/decoding.cc:733-945`).
//!
//! The choice is the arg-max of the processed log-softmax (the first maximum, as
//! `std::max_element`), or a draw (see [`super::sample`]). The score adds each chosen token's
//! log probability in `f32`, whatever the logits' type, because the result keeps a `float`
//! (`:919-920`). The end token is not kept in the tokens but its log probability is in the
//! score. With `best_of > 1` each replica is its own row and the window keeps the best
//! `best_of` by final score (`:753-807`).

use super::Arithmetic;
use super::sample::{SampleKey, gumbel_choice};

/// How a row picks its next token.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Choice {
    /// The most probable token.
    Best,
    /// A draw at `temperature` with the row's key.
    Sample {
        /// Sampling temperature (> 0).
        temperature: f32,
        /// The row's draw key.
        key: SampleKey,
    },
}

/// One greedy or sampled row.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Row {
    /// Generated tokens, without the end token.
    pub tokens: Vec<u32>,
    /// Summed log probability, end token included.
    pub score: f32,
    /// Whether the row has emitted the end token or reached the step limit.
    pub finished: bool,
    rule: RowRule,
}

impl Row {
    /// A row before its first step.
    #[must_use]
    pub(crate) fn new(choice: Choice, eot: u32, step_limit: usize, arithmetic: Arithmetic) -> Self {
        Self {
            tokens: Vec::new(),
            score: 0.0,
            finished: false,
            rule: RowRule {
                choice,
                eot,
                step_limit,
                arithmetic,
            },
        }
    }

    /// One step from the processed log-softmax.
    ///
    /// While the row is alive its step index equals the number of tokens it holds, because the
    /// end token, the only one not kept, finishes it.
    pub(crate) fn advance(&mut self, log_probs: &[f32]) {
        if self.finished {
            return;
        }
        let step = self.tokens.len();
        let decision = self.rule.decide(log_probs, step);
        self.score += decision.log_prob;
        if decision.token != self.rule.eot {
            self.tokens.push(decision.token);
        }
        self.finished = decision.finished;
    }
}

/// One row's decision at one step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct RowStep {
    /// The chosen token (the end token included).
    pub token: u32,
    /// Its log probability, added to the row's score in `f32` (`:919-920`).
    pub log_prob: f32,
    /// Whether the row ends here: the end token, or the last step.
    pub finished: bool,
}

/// What a row decides with. The host reference ([`Row`]) and the decode lane both apply it.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct RowRule {
    /// How the token is chosen.
    pub choice: Choice,
    /// The end token.
    pub eot: u32,
    /// Decoding steps allowed (see [`crate::search::step_limit`]).
    pub step_limit: usize,
    /// Score arithmetic.
    pub arithmetic: Arithmetic,
}

impl RowRule {
    /// The decision at `step` from the row's processed log-softmax.
    #[must_use]
    pub(crate) fn decide(&self, log_probs: &[f32], step: usize) -> RowStep {
        let token = match self.choice {
            Choice::Best => argmax(log_probs),
            Choice::Sample { temperature, key } => {
                let step_index = u32::try_from(step).unwrap_or(u32::MAX);
                let arithmetic = self.arithmetic;
                gumbel_choice(log_probs, temperature, key, step_index, |x| {
                    arithmetic.round(x)
                })
            }
        };
        RowStep {
            token,
            log_prob: log_probs
                .get(token as usize)
                .copied()
                .unwrap_or(f32::NEG_INFINITY),
            finished: token == self.eot || step + 1 == self.step_limit,
        }
    }
}

/// The first maximum.
fn argmax(values: &[f32]) -> u32 {
    let mut best = (0u32, f32::NEG_INFINITY);
    for (index, value) in (0u32..).zip(values) {
        if *value > best.1 {
            best = (index, *value);
        }
    }
    best.0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn greedy_takes_the_first_maximum_and_keeps_eot_out_of_the_tokens() {
        let mut row = Row::new(Choice::Best, 3, 10, Arithmetic::F32);
        row.advance(&[-2.0, -0.5, -0.5, -3.0]);
        assert_eq!(row.tokens, [1]);
        row.advance(&[-2.0, -2.0, -2.0, -0.1]);
        assert_eq!(row.tokens, [1]);
        assert!(row.finished);
        assert_eq!(row.score, -0.6);
    }

    #[test]
    fn the_last_step_finishes_a_row_and_keeps_its_token() {
        let mut row = Row::new(Choice::Best, 1, 1, Arithmetic::F32);
        row.advance(&[-0.1, -2.0]);
        assert_eq!(row.tokens, [0]);
        assert!(row.finished);
    }

    #[test]
    fn a_sampled_row_scores_the_untempered_log_probability() {
        let log_probs = [-0.2f32, -1.9, -3.0];
        let key = SampleKey {
            seed: 5,
            window: 0,
            row: 0,
        };
        let choice = Choice::Sample {
            temperature: 2.5,
            key,
        };
        let mut row = Row::new(choice, 9, 10, Arithmetic::F32);
        row.advance(&log_probs);
        let token = row.tokens[0] as usize;
        assert_eq!(
            token,
            gumbel_choice(&log_probs, 2.5, key, 0, |x| x) as usize
        );
        assert_eq!(row.score, log_probs[token]);
    }
}
