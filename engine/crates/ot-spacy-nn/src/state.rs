//! spaCy's parse state `StateC` (`spacy/pipeline/_parser_internals/_state.pxd`), shared by the
//! arc-eager parser and the BILUO entity recogniser.
//!
//! Ported line by line, including two behaviours that look like slips but decide the features
//! the model sees, so they are kept:
//!
//! * `map_del_arc` (`_state.pxd:338-355`) pops an arc only when it is the last of its head's
//!   list; for any other position it modifies a *copy* of the arc (`arc = arcs.at(i)` copies the
//!   struct in Cython), so the stale arc stays and still counts in `State::left_child` and
//!   `State::right_child`.
//! * `nth_child` walks the head's arcs from the most recent backwards, skipping only arcs whose
//!   child is `-1`.

use std::collections::BTreeSet;

/// What the state machine reads from each token of the document.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct StateToken {
    /// `TokenC.sent_start`: 1 starts a sentence, -1 cannot start one, 0 unknown.
    pub sent_start: i8,
    /// The token is whitespace (`IS_SPACE`).
    pub is_space: bool,
    /// `TokenC.ent_iob` before the recogniser runs: 0 missing, 1 I, 2 O, 3 B.
    pub ent_iob: u8,
    /// `TokenC.ent_type` before the recogniser runs, as an index into the recogniser's labels
    /// (`None` for no type).
    pub ent_type: Option<usize>,
}

/// An arc: head, child and label (an index into the system's label table).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Arc {
    /// Head token, or -1 once deleted.
    pub head: i32,
    /// Child token, or -1 once deleted.
    pub child: i32,
    /// Label index.
    pub label: usize,
}

/// An entity span; `end == -1` while open.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct EntSpan {
    /// First token.
    pub start: i32,
    /// One past the last token, or -1 while open.
    pub end: i32,
    /// Label index.
    pub label: usize,
}

/// The parse state of one document.
#[derive(Clone, Debug)]
pub struct State<'a> {
    tokens: &'a [StateToken],
    heads: Vec<i32>,
    stack: Vec<i32>,
    rebuffer: Vec<i32>,
    ents: Vec<EntSpan>,
    left_arcs: Vec<Vec<Arc>>,
    right_arcs: Vec<Vec<Arc>>,
    unshiftable: Vec<bool>,
    sent_starts: BTreeSet<i32>,
    b_i: i32,
    empty: StateToken,
}

fn len_i32(len: usize) -> i32 {
    i32::try_from(len).unwrap_or(i32::MAX)
}

impl<'a> State<'a> {
    /// A fresh state over a document (`StateC.__init__`).
    #[must_use]
    pub fn new(tokens: &'a [StateToken]) -> Self {
        let n = tokens.len();
        Self {
            tokens,
            heads: vec![-1; n],
            stack: Vec::new(),
            rebuffer: Vec::new(),
            ents: Vec::new(),
            left_arcs: vec![Vec::new(); n],
            right_arcs: vec![Vec::new(); n],
            unshiftable: vec![false; n],
            sent_starts: BTreeSet::new(),
            b_i: 0,
            empty: StateToken::default(),
        }
    }

    /// Number of tokens.
    #[must_use]
    pub(crate) fn length(&self) -> i32 {
        len_i32(self.tokens.len())
    }

    /// The token at `i`, or the empty token outside the document (`safe_get`).
    #[must_use]
    pub(crate) fn token(&self, i: i32) -> &StateToken {
        usize::try_from(i)
            .ok()
            .and_then(|i| self.tokens.get(i))
            .unwrap_or(&self.empty)
    }

    /// The `i`-th item from the top of the stack, or -1.
    #[must_use]
    pub(crate) fn s(&self, i: i32) -> i32 {
        let Ok(i) = usize::try_from(i) else {
            return -1;
        };
        if i >= self.stack.len() {
            return -1;
        }
        self.stack[self.stack.len() - (i + 1)]
    }

    /// The `i`-th item of the buffer, or -1.
    #[must_use]
    pub(crate) fn b(&self, i: i32) -> i32 {
        let Ok(iu) = usize::try_from(i) else {
            return -1;
        };
        if iu < self.rebuffer.len() {
            return self.rebuffer[self.rebuffer.len() - (iu + 1)];
        }
        let b_i = self.b_i + (i - len_i32(self.rebuffer.len()));
        if b_i >= self.length() { -1 } else { b_i }
    }

    /// The head of `child`, or -1.
    #[must_use]
    pub(crate) fn h(&self, child: i32) -> i32 {
        if child < 0 || child >= self.length() {
            return -1;
        }
        self.heads[child as usize]
    }

    /// The first token of the most recent entity, or -1 (`E`).
    #[must_use]
    pub(crate) fn e(&self) -> i32 {
        self.ents.last().map_or(-1, |e| e.start)
    }

    fn nth_child(arcs: &[Vec<Arc>], head: i32, idx: i32) -> i32 {
        if idx < 1 {
            return -1;
        }
        let Some(list) = usize::try_from(head).ok().and_then(|h| arcs.get(h)) else {
            return -1;
        };
        let mut seen = 0;
        for arc in list.iter().rev() {
            if arc.child != -1 {
                seen += 1;
                if seen == idx {
                    return arc.child;
                }
            }
        }
        -1
    }

    /// The `idx`-th most recent left child of `head` (`L`).
    #[must_use]
    pub(crate) fn left_child(&self, head: i32, idx: i32) -> i32 {
        Self::nth_child(&self.left_arcs, head, idx)
    }

    /// The `idx`-th most recent right child of `head` (`R`).
    #[must_use]
    pub(crate) fn right_child(&self, head: i32, idx: i32) -> i32 {
        Self::nth_child(&self.right_arcs, head, idx)
    }

    /// Tokens left in the buffer.
    #[must_use]
    pub(crate) fn buffer_length(&self) -> i32 {
        (self.length() - self.b_i) + len_i32(self.rebuffer.len())
    }

    /// Stack depth.
    #[must_use]
    pub(crate) fn stack_depth(&self) -> i32 {
        len_i32(self.stack.len())
    }

    /// No moves remain.
    #[must_use]
    pub fn is_final(&self) -> bool {
        self.stack_depth() <= 0 && self.buffer_length() == 0
    }

    /// The token is marked as unable to start a sentence.
    #[must_use]
    pub(crate) fn cannot_sent_start(&self, word: i32) -> bool {
        word >= 0 && word < self.length() && self.tokens[word as usize].sent_start == -1
    }

    /// The token starts a sentence, preset or by a `BREAK`.
    #[must_use]
    pub(crate) fn is_sent_start(&self, word: i32) -> bool {
        if word < 0 || word >= self.length() {
            return false;
        }
        self.tokens[word as usize].sent_start == 1 || self.sent_starts.contains(&word)
    }

    /// Marks a sentence start.
    pub(crate) fn set_sent_start(&mut self, word: i32) {
        self.sent_starts.insert(word);
    }

    /// The token has a head.
    #[must_use]
    pub(crate) fn has_head(&self, child: i32) -> bool {
        self.h(child) >= 0
    }

    /// The most recent entity is open.
    #[must_use]
    pub(crate) fn entity_is_open(&self) -> bool {
        self.ents.last().is_some_and(|e| e.end == -1)
    }

    /// The most recent entity, or an empty span.
    #[must_use]
    pub(crate) fn last_ent(&self) -> EntSpan {
        self.ents.last().copied().unwrap_or(EntSpan {
            start: 0,
            end: 0,
            label: 0,
        })
    }

    /// Every entity opened so far.
    #[must_use]
    pub(crate) fn ents(&self) -> &[EntSpan] {
        &self.ents
    }

    /// The token was put back on the buffer by an unshift.
    #[must_use]
    pub(crate) fn is_unshiftable(&self, item: i32) -> bool {
        usize::try_from(item)
            .ok()
            .and_then(|i| self.unshiftable.get(i))
            .copied()
            .unwrap_or(false)
    }

    /// Clears the unshift mark.
    pub(crate) fn set_reshiftable(&mut self, item: i32) {
        if let Some(mark) = usize::try_from(item)
            .ok()
            .and_then(|i| self.unshiftable.get_mut(i))
        {
            *mark = false;
        }
    }

    /// Moves the front of the buffer onto the stack.
    pub(crate) fn push(&mut self) {
        let b0 = if let Some(b0) = self.rebuffer.pop() {
            b0
        } else {
            self.b_i += 1;
            self.b_i - 1
        };
        self.stack.push(b0);
    }

    /// Pops the stack.
    pub(crate) fn pop(&mut self) {
        self.stack.pop();
    }

    /// Ends the parse (`force_final`).
    pub(crate) fn force_final(&mut self) {
        self.stack.clear();
        self.b_i = self.length();
    }

    /// Moves the stack top back to the buffer and marks it.
    pub(crate) fn unshift(&mut self) {
        if let Some(s0) = self.stack.pop() {
            if let Some(mark) = usize::try_from(s0)
                .ok()
                .and_then(|i| self.unshiftable.get_mut(i))
            {
                *mark = true;
            }
            self.rebuffer.push(s0);
        }
    }

    /// Adds an arc, deleting the child's previous one first.
    pub(crate) fn add_arc(&mut self, head: i32, child: i32, label: usize) {
        if self.has_head(child) {
            self.del_arc(self.h(child), child);
        }
        let arc = Arc { head, child, label };
        let (Ok(h), Ok(c)) = (usize::try_from(head), usize::try_from(child)) else {
            return;
        };
        if head > child {
            self.left_arcs[h].push(arc);
        } else {
            self.right_arcs[h].push(arc);
        }
        self.heads[c] = head;
    }

    fn del_arc(&mut self, head: i32, child: i32) {
        let lists = if head > child {
            &mut self.left_arcs
        } else {
            &mut self.right_arcs
        };
        let Some(list) = usize::try_from(head).ok().and_then(|h| lists.get_mut(h)) else {
            return;
        };
        if list
            .last()
            .is_some_and(|arc| arc.head == head && arc.child == child)
        {
            list.pop();
        }
        // Any other position: spaCy clears a copy of the arc, so the list is unchanged.
    }

    /// The live arcs, left lists then right lists, each by head in token order.
    #[must_use]
    pub(crate) fn arcs(&self) -> Vec<Arc> {
        self.left_arcs
            .iter()
            .chain(&self.right_arcs)
            .flatten()
            .filter(|a| a.head != -1 && a.child != -1)
            .copied()
            .collect()
    }

    /// Opens an entity at the front of the buffer.
    pub(crate) fn open_ent(&mut self, label: usize) {
        self.ents.push(EntSpan {
            start: self.b(0),
            end: -1,
            label,
        });
    }

    /// Closes the most recent entity after the front of the buffer.
    pub(crate) fn close_ent(&mut self) {
        let end = self.b(0) + 1;
        if let Some(ent) = self.ents.last_mut() {
            ent.end = end;
        }
    }

    /// The `n` context tokens the model scores (`set_context_tokens`), -1 for none.
    #[must_use]
    pub fn context_tokens(&self, n: usize) -> Vec<i32> {
        let mut ids = vec![-1; n];
        match n {
            3 => {
                ids[0] = self.b(0).max(-1);
                ids[1] = if self.entity_is_open() { self.e() } else { -1 };
                ids[2] = if ids[0] == -1 || ids[1] == -1 {
                    -1
                } else {
                    ids[0] - 1
                };
            }
            8 => {
                ids[0] = self.b(0);
                ids[1] = self.b(1);
                ids[2] = self.s(0);
                ids[3] = self.s(1);
                ids[4] = self.s(2);
                ids[5] = self.left_child(self.b(0), 1);
                ids[6] = self.left_child(self.s(0), 1);
                ids[7] = self.right_child(self.s(0), 1);
            }
            _ => {}
        }
        for id in &mut ids {
            if *id < 0 {
                *id = -1;
            }
        }
        ids
    }
}
