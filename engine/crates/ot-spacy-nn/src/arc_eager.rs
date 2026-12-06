//! spaCy's non-monotonic arc-eager transition system
//! (`spacy/pipeline/_parser_internals/arc_eager.pyx`): move validity (`Shift`, `Reduce`,
//! `LeftArc`, `RightArc`, `Break`, lines 323-574), the transitions, `set_valid` (788-811) and
//! `set_annotations` (750-757).

use crate::greedy::TransitionSystem;
use crate::moves::{MoveClass, read_moves};
use crate::state::State;
use crate::{Error, Result};

const SHIFT: u8 = 0;
const REDUCE: u8 = 1;
const LEFT: u8 = 2;
const RIGHT: u8 = 3;
const BREAK: u8 = 4;

/// The label `learn_tokens` uses; its arcs are only valid between adjacent tokens.
const SUBTOK: &str = "subtok";

/// The parser's moves and label table.
#[derive(Clone, Debug)]
pub struct ArcEager {
    moves: Vec<MoveClass>,
    labels: Vec<String>,
    move_labels: Vec<usize>,
    subtok: Option<usize>,
}

/// The annotations the parser writes, before `deprojectivize`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Parse {
    /// Absolute head index of every token (a root is its own head).
    pub heads: Vec<usize>,
    /// Dependency label of every token, as the parser predicted it (may carry `||`).
    pub deps: Vec<String>,
}

impl ArcEager {
    /// Reads the parser's `moves` file.
    ///
    /// # Errors
    /// [`Error::Config`] when the file is unreadable or names an unknown action.
    pub fn from_moves(bytes: &[u8]) -> Result<Self> {
        let moves = read_moves(bytes, |_, _| true)?;
        if let Some(bad) = moves.iter().find(|m| m.action > BREAK) {
            return Err(Error::Config(format!(
                "arc-eager action {} unknown",
                bad.action
            )));
        }
        let mut labels: Vec<String> = Vec::new();
        let mut move_labels = Vec::with_capacity(moves.len());
        for m in &moves {
            let index = labels
                .iter()
                .position(|l| *l == m.label)
                .unwrap_or_else(|| {
                    labels.push(m.label.clone());
                    labels.len() - 1
                });
            move_labels.push(index);
        }
        let subtok = labels.iter().position(|l| l == SUBTOK);
        Ok(Self {
            moves,
            labels,
            move_labels,
            subtok,
        })
    }

    /// Label strings, by label index.
    #[must_use]
    pub fn labels(&self) -> &[String] {
        &self.labels
    }

    /// The move classes, in model output order.
    #[must_use]
    pub fn moves(&self) -> &[MoveClass] {
        &self.moves
    }

    /// The heads and labels the final state implies (`ArcEager.set_annotations`): every arc sets
    /// its child's head and label; tokens left without a head become roots labelled `ROOT`.
    #[must_use]
    pub fn annotations(&self, state: &State<'_>) -> Parse {
        let n = usize::try_from(state.length()).unwrap_or(0);
        let mut heads: Vec<usize> = (0..n).collect();
        let mut deps: Vec<String> = vec![String::new(); n];
        for arc in state.arcs() {
            let (Ok(child), Ok(head)) = (usize::try_from(arc.child), usize::try_from(arc.head))
            else {
                continue;
            };
            heads[child] = head;
            deps[child].clone_from(&self.labels[arc.label]);
        }
        for (i, dep) in deps.iter_mut().enumerate() {
            if heads[i] == i {
                "ROOT".clone_into(dep);
            }
        }
        Parse { heads, deps }
    }

    fn valid_kind(state: &State<'_>, kind: u8, subtok_label: bool) -> bool {
        match kind {
            SHIFT => shift_valid(state),
            REDUCE => reduce_valid(state),
            LEFT | RIGHT => arc_valid(state, subtok_label),
            _ => break_valid(state),
        }
    }
}

fn shift_valid(st: &State<'_>) -> bool {
    if st.stack_depth() == 0 {
        true
    } else if st.buffer_length() < 2 {
        false
    } else {
        !st.is_sent_start(st.b(0)) && !st.is_unshiftable(st.b(0))
    }
}

fn reduce_valid(st: &State<'_>) -> bool {
    if st.stack_depth() == 0 {
        false
    } else if st.buffer_length() == 0 {
        true
    } else {
        !(st.stack_depth() == 1 && st.cannot_sent_start(st.b(0)))
    }
}

fn arc_valid(st: &State<'_>, subtok_label: bool) -> bool {
    if st.stack_depth() == 0 || st.buffer_length() == 0 || st.is_sent_start(st.b(0)) {
        false
    } else {
        !(subtok_label && st.s(0) != st.b(0) - 1)
    }
}

fn break_valid(st: &State<'_>) -> bool {
    st.buffer_length() >= 2
        && st.b(1) == st.b(0) + 1
        && !st.is_sent_start(st.b(1))
        && !st.cannot_sent_start(st.b(1))
}

impl TransitionSystem for ArcEager {
    fn n_moves(&self) -> usize {
        self.moves.len()
    }

    fn n_features(&self) -> usize {
        8
    }

    fn set_valid(&self, state: &State<'_>, out: &mut [bool]) {
        let by_kind: [bool; 5] =
            [SHIFT, REDUCE, LEFT, RIGHT, BREAK].map(|kind| Self::valid_kind(state, kind, false));
        for ((valid, m), label) in out.iter_mut().zip(&self.moves).zip(&self.move_labels) {
            *valid = if Some(*label) == self.subtok {
                Self::valid_kind(state, m.action, true)
            } else {
                by_kind[usize::from(m.action)]
            };
        }
    }

    fn apply(&self, state: &mut State<'_>, class: usize) {
        let (Some(m), Some(&label)) = (self.moves.get(class), self.move_labels.get(class)) else {
            return;
        };
        match m.action {
            SHIFT => state.push(),
            REDUCE => {
                if state.has_head(state.s(0)) || state.stack_depth() == 1 {
                    state.pop();
                } else {
                    state.unshift();
                }
            }
            LEFT => {
                state.add_arc(state.b(0), state.s(0), label);
                state.set_reshiftable(state.b(0));
                state.pop();
            }
            RIGHT => {
                state.add_arc(state.s(0), state.b(0), label);
                state.push();
            }
            _ => state.set_sent_start(state.b(1)),
        }
    }
}
