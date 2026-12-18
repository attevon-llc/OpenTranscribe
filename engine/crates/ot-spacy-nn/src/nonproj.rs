//! The parser's post-processing: `nonproj.deprojectivize`
//! (`spacy/pipeline/_parser_internals/nonproj.pyx`, `deprojectivize` and `_find_new_head`) and
//! the tree bookkeeping both it and `ArcEager.set_annotations` call, `set_children_from_heads`
//! (`spacy/tokens/doc.pyx`), which yields the sentence starts the entity recogniser reads.
//!
//! `_find_new_head` walks `Token.children`, which scans each head's `[l_edge, r_edge]` range
//! (`spacy/tokens/token.pyx`, `lefts` and `rights`); `deprojectivize` rewrites heads while it
//! iterates and only recomputes the edges at the end, so the search sees the new heads within
//! the old edges. [`Tree`] keeps both, as spaCy does.

/// A dependency tree with spaCy's per-token edges.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Tree {
    /// Absolute head of every token (a root is its own head).
    pub heads: Vec<usize>,
    /// Dependency labels.
    pub deps: Vec<String>,
    /// Leftmost token of each subtree.
    pub l_edge: Vec<usize>,
    /// Rightmost token of each subtree.
    pub r_edge: Vec<usize>,
    /// `TokenC.sent_start`: 1 or -1 once the tree is set.
    pub sent_start: Vec<i8>,
}

/// The `||` that joins a lifted arc's label and its original head's label.
const DELIMITER: &str = "||";

impl Tree {
    /// A tree from heads and labels, with edges and sentence starts set.
    #[must_use]
    pub fn new(heads: Vec<usize>, deps: Vec<String>) -> Self {
        let n = heads.len();
        let mut tree = Self {
            heads,
            deps,
            l_edge: (0..n).collect(),
            r_edge: (0..n).collect(),
            sent_start: vec![0; n],
        };
        tree.set_children_from_heads();
        tree
    }

    /// `set_children_from_heads(tokens, 0, length)`.
    pub(crate) fn set_children_from_heads(&mut self) {
        let n = self.heads.len();
        for i in 0..n {
            self.l_edge[i] = i;
            self.r_edge[i] = i;
        }
        let mut loop_count = 0;
        while !self.set_edges_pass() {
            if loop_count > 10 {
                break;
            }
            loop_count += 1;
        }
        for s in &mut self.sent_start {
            *s = -1;
        }
        for i in 0..n {
            // Every token carries a label after the parser, so none has a missing head.
            if self.heads[i] == i {
                let edge = self.l_edge[i];
                self.sent_start[edge] = 1;
            }
        }
    }

    /// One pass of `_set_lr_kids_and_edges`; true when every head lies in its sentence.
    fn set_edges_pass(&mut self) -> bool {
        let n = self.heads.len();
        for i in 0..n {
            let head = self.heads[i];
            if self.l_edge[i] < self.l_edge[head] {
                self.l_edge[head] = self.l_edge[i];
            }
            if self.r_edge[i] > self.r_edge[head] {
                self.r_edge[head] = self.r_edge[i];
            }
        }
        for i in (0..n).rev() {
            let head = self.heads[i];
            if self.r_edge[i] > self.r_edge[head] {
                self.r_edge[head] = self.r_edge[i];
            }
            if self.l_edge[i] < self.l_edge[head] {
                self.l_edge[head] = self.l_edge[i];
            }
        }
        let starts: std::collections::BTreeSet<usize> = (0..n)
            .filter(|&i| self.heads[i] == i)
            .map(|i| self.l_edge[i])
            .collect();
        let mut sent_start = 0;
        for i in 0..n {
            if (i > 0 && starts.contains(&i)) || i + 1 == n {
                let sent_end = i;
                for j in sent_start..sent_end {
                    let head = self.heads[j];
                    if head < sent_start || head > sent_end {
                        return false;
                    }
                }
                sent_start = i;
            }
        }
        true
    }

    /// `Token.children`: left children from `l_edge`, then right children up to `r_edge`.
    fn children(&self, head: usize) -> Vec<usize> {
        let left = (self.l_edge[head]..head).filter(|&j| self.heads[j] == head);
        let right = (head + 1..=self.r_edge[head]).filter(|&j| self.heads[j] == head);
        left.chain(right).collect()
    }

    /// `nonproj.deprojectivize`: re-attaches every token whose label carries `||` to the
    /// nearest token below its current head with the named label, then resets the edges.
    pub fn deprojectivize(&mut self, is_space: &[bool]) {
        for i in 0..self.heads.len() {
            let Some((new_label, head_label)) = self.deps[i].split_once(DELIMITER) else {
                continue;
            };
            let (new_label, head_label) = (new_label.to_owned(), head_label.to_owned());
            let new_head = self.find_new_head(i, &head_label, is_space);
            self.heads[i] = new_head;
            self.deps[i] = new_label;
        }
        self.set_children_from_heads();
    }

    /// `_find_new_head`: breadth-first below the current head, skipping whitespace and the
    /// token itself; the current head when nothing matches.
    fn find_new_head(&self, token: usize, head_label: &str, is_space: &[bool]) -> usize {
        let mut queue = vec![self.heads[token]];
        // A well-formed tree is finite; the bound only stops a malformed one from looping.
        for _ in 0..=self.heads.len() {
            if queue.is_empty() {
                break;
            }
            let mut next = Vec::new();
            for &q in &queue {
                for child in self.children(q) {
                    if is_space.get(child).copied().unwrap_or(false) || child == token {
                        continue;
                    }
                    if self.deps[child] == head_label {
                        return child;
                    }
                    next.push(child);
                }
            }
            queue = next;
        }
        self.heads[token]
    }
}
