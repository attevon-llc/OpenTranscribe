//! spaCy's BILUO entity transition system (`spacy/pipeline/_parser_internals/ner.pyx`):
//! `Begin`, `In`, `Last`, `Unit`, `Out` validity and transitions (lines 362-666), the
//! `add_action` filter (no labelled `OUT`, no `MISSING`) and `set_annotations` (270-279).
//! Preset entities (`ent_iob` 1 or 3 on a token) are honoured as spaCy does, although the
//! `en_core_web_sm` pipeline never presets any.

use crate::greedy::TransitionSystem;
use crate::moves::{MoveClass, read_moves};
use crate::state::State;
use crate::{Error, Result};

const MISSING: u8 = 0;
const BEGIN: u8 = 1;
const IN: u8 = 2;
const LAST: u8 = 3;
const UNIT: u8 = 4;
const OUT: u8 = 5;

/// The recogniser's moves and entity labels.
#[derive(Clone, Debug)]
pub struct Biluo {
    moves: Vec<MoveClass>,
    labels: Vec<String>,
    /// Per move: the label index, `None` for label 0 (the empty label).
    move_labels: Vec<Option<usize>>,
}

impl Biluo {
    /// Reads the recogniser's `moves` file.
    ///
    /// # Errors
    /// [`Error::Config`] when the file is unreadable or names an unknown action.
    pub fn from_moves(bytes: &[u8]) -> Result<Self> {
        let moves = read_moves(bytes, |action, label| {
            action != MISSING && !(action == OUT && !label.is_empty())
        })?;
        if let Some(bad) = moves.iter().find(|m| m.action > OUT) {
            return Err(Error::Config(format!(
                "BILUO action {} unknown",
                bad.action
            )));
        }
        let mut labels: Vec<String> = Vec::new();
        let mut move_labels = Vec::with_capacity(moves.len());
        for m in &moves {
            if m.label.is_empty() {
                move_labels.push(None);
                continue;
            }
            let index = labels
                .iter()
                .position(|l| *l == m.label)
                .unwrap_or_else(|| {
                    labels.push(m.label.clone());
                    labels.len() - 1
                });
            move_labels.push(Some(index));
        }
        Ok(Self {
            moves,
            labels,
            move_labels,
        })
    }

    /// Entity label strings, by label index.
    #[must_use]
    pub fn labels(&self) -> &[String] {
        &self.labels
    }

    /// The move classes, in model output order.
    #[must_use]
    pub fn moves(&self) -> &[MoveClass] {
        &self.moves
    }

    /// The finished entities `(start, end, label index)` (`BiluoPushDown.set_annotations`).
    #[must_use]
    pub fn entities(&self, state: &State<'_>) -> Vec<(usize, usize, usize)> {
        state
            .ents()
            .iter()
            .filter_map(|e| {
                let start = usize::try_from(e.start).ok()?;
                let end = usize::try_from(e.end).ok()?;
                Some((start, end, e.label))
            })
            .collect()
    }

    fn valid(state: &State<'_>, action: u8, label: Option<usize>) -> bool {
        match action {
            BEGIN => begin_valid(state, label),
            IN => in_valid(state, label),
            LAST => last_valid(state, label),
            UNIT => unit_valid(state, label),
            OUT => out_valid(state),
            _ => false,
        }
    }
}

fn begin_valid(st: &State<'_>, label: Option<usize>) -> bool {
    let b0 = *st.token(st.b(0));
    let b1 = *st.token(st.b(1));
    if st.entity_is_open() || st.buffer_length() < 2 {
        return false;
    }
    let Some(label) = label else {
        return false;
    };
    if b0.ent_iob == 1 {
        false
    } else if b0.ent_iob == 3 {
        b0.ent_type == Some(label) && b1.ent_iob == 1
    } else {
        b1.ent_iob != 3 && b1.sent_start != 1 && !b0.is_space
    }
}

fn in_valid(st: &State<'_>, label: Option<usize>) -> bool {
    if !st.entity_is_open() || st.buffer_length() < 2 {
        return false;
    }
    let b0 = *st.token(st.b(0));
    let b1 = *st.token(st.b(1));
    let Some(label) = label else {
        return false;
    };
    if st.last_ent().label != label || b0.ent_iob == 3 || b1.ent_iob == 3 {
        false
    } else if b0.ent_iob == 1 {
        !matches!(b1.ent_iob, 0 | 2) && b0.ent_type == Some(label)
    } else {
        !(st.b(1) != -1 && b1.sent_start == 1)
    }
}

fn last_valid(st: &State<'_>, label: Option<usize>) -> bool {
    let b0 = *st.token(st.b(0));
    let b1 = *st.token(st.b(1));
    let Some(label) = label else {
        return false;
    };
    if !st.entity_is_open() {
        false
    } else if b0.ent_iob == 1 && b1.ent_iob != 1 {
        b0.ent_type == Some(label)
    } else {
        st.last_ent().label == label && b1.ent_iob != 1
    }
}

fn unit_valid(st: &State<'_>, label: Option<usize>) -> bool {
    let b0 = *st.token(st.b(0));
    let b1 = *st.token(st.b(1));
    let Some(label) = label else {
        return b0.ent_type.is_none() && b0.ent_iob == 3;
    };
    if st.entity_is_open() || b1.ent_iob == 1 {
        false
    } else if b0.ent_iob == 3 {
        b0.ent_type == Some(label)
    } else {
        !b0.is_space
    }
}

fn out_valid(st: &State<'_>) -> bool {
    let b0 = st.token(st.b(0));
    !st.entity_is_open() && b0.ent_iob != 3 && b0.ent_iob != 1
}

impl TransitionSystem for Biluo {
    fn n_moves(&self) -> usize {
        self.moves.len()
    }

    fn n_features(&self) -> usize {
        3
    }

    fn set_valid(&self, state: &State<'_>, out: &mut [bool]) {
        for ((valid, m), label) in out.iter_mut().zip(&self.moves).zip(&self.move_labels) {
            *valid = Self::valid(state, m.action, *label);
        }
    }

    fn apply(&self, state: &mut State<'_>, class: usize) {
        let (Some(m), Some(label)) = (self.moves.get(class), self.move_labels.get(class)) else {
            return;
        };
        let label = label.unwrap_or(usize::MAX);
        match m.action {
            BEGIN => state.open_ent(label),
            LAST => state.close_ent(),
            UNIT => {
                state.open_ent(label);
                state.close_ent();
            }
            _ => {}
        }
        state.push();
        state.pop();
    }
}
