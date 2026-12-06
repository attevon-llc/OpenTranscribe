//! spaCy's greedy transition loop (`TransitionParser._parseC` and `c_transition_batch`,
//! `spacy/pipeline/transition_parser.pyx:317-379`): score the state, mark the valid moves,
//! take the first highest-scoring valid move (`arg_max_if_valid`, a strict `>` scan), and end
//! the parse when no move is valid (`force_final`). One document at a time: spaCy's batching
//! only stacks independent states into one matrix product.

use crate::parser_model::{ParserModel, Precomputed};
use crate::state::State;

/// A transition system the loop can drive.
pub trait TransitionSystem {
    /// Number of move classes.
    fn n_moves(&self) -> usize;
    /// Context tokens per state the model reads (`nF`).
    fn n_features(&self) -> usize;
    /// Writes the validity of every move class for this state (`set_valid`).
    fn set_valid(&self, state: &State<'_>, out: &mut [bool]);
    /// Applies a move class.
    fn apply(&self, state: &mut State<'_>, class: usize);
}

/// One step of the loop, for the oracle comparison and the margin report.
#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    /// The move taken, `None` when no move was valid and the parse was forced to end.
    pub action: Option<usize>,
    /// The valid move classes.
    pub valid: Vec<usize>,
    /// Every move's score.
    pub scores: Vec<f32>,
}

impl Step {
    /// Best valid score minus the runner-up valid score (`None` with fewer than two valid
    /// moves): how far the decision is from flipping.
    #[must_use]
    pub fn margin(&self) -> Option<f32> {
        let mut scores: Vec<f32> = self.valid.iter().map(|&i| self.scores[i]).collect();
        if scores.len() < 2 {
            return None;
        }
        scores.sort_by(|a, b| b.total_cmp(a));
        Some(scores[0] - scores[1])
    }
}

/// The first valid move with the highest score, or `None`.
#[must_use]
pub fn arg_max_if_valid(scores: &[f32], valid: &[bool]) -> Option<usize> {
    let mut best: Option<usize> = None;
    for (i, (&score, &ok)) in scores.iter().zip(valid).enumerate() {
        if ok && best.is_none_or(|b| score > scores[b]) {
            best = Some(i);
        }
    }
    best
}

/// Runs the loop to the end, recording every step when `trace` is given.
pub fn parse<T: TransitionSystem>(
    model: &ParserModel,
    pre: &Precomputed,
    system: &T,
    state: &mut State<'_>,
    mut trace: Option<&mut Vec<Step>>,
) {
    let mut valid = vec![false; system.n_moves()];
    while !state.is_final() {
        let context = state.context_tokens(system.n_features());
        let scores = model.scores(pre, &context);
        system.set_valid(state, &mut valid);
        let action = arg_max_if_valid(&scores, &valid);
        match action {
            Some(class) => system.apply(state, class),
            None => state.force_final(),
        }
        if let Some(steps) = trace.as_deref_mut() {
            steps.push(Step {
                action,
                valid: valid
                    .iter()
                    .enumerate()
                    .filter_map(|(i, &ok)| ok.then_some(i))
                    .collect(),
                scores,
            });
        }
    }
}

/// Replays a recorded move sequence without the model (the transition-system replay test).
/// Returns the index of the first move that is not valid in its state, if any.
pub fn replay<T: TransitionSystem>(
    system: &T,
    state: &mut State<'_>,
    actions: &[usize],
) -> Option<usize> {
    let mut valid = vec![false; system.n_moves()];
    for (step, &class) in actions.iter().enumerate() {
        system.set_valid(state, &mut valid);
        if !valid.get(class).copied().unwrap_or(false) {
            return Some(step);
        }
        system.apply(state, class);
    }
    None
}
