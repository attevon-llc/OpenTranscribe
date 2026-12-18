//! The threshold graph: a union-find that the pair passes write their edges to.
//!
//! Every flat cluster of complete linkage at cut `t` is a clique of the graph whose edges are the
//! pairs with distance at most `t` (its merge height is its largest pairwise distance), and every
//! merge below `t` joins two clusters of one connected component. Complete linkage run on each
//! component alone therefore gives the flat clusters of the whole input, and nothing but this
//! structure (O(N) memory) is kept of all the pairs that were looked at.

use crate::ClusterError;
use crate::normalise::Normalised;

/// Where a pair pass writes the pairs it accepts.
pub trait PairSink {
    /// Records that kept rows `i` and `j` are at most the cut distance apart.
    fn edge(&mut self, i: usize, j: usize);
}

/// The cut as both the pair passes and the dendrogram cut apply it, so they cannot disagree.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Cut {
    /// `1 - min_raw_cosine`, in f64 (v0.7.0's `fcluster` argument).
    pub max_distance: f64,
}

impl Cut {
    /// The cut of a raw-cosine threshold.
    #[must_use]
    pub(crate) fn new(min_raw_cosine: f64) -> Self {
        Self {
            max_distance: 1.0 - min_raw_cosine,
        }
    }

    /// The cosine at the cut, `1 - max_distance`.
    #[must_use]
    pub(crate) fn cosine(&self) -> f64 {
        1.0 - self.max_distance
    }

    /// Whether two vectors with cosine `dot` are joined: the distance v0.7.0 would compute, in
    /// f32, widened and compared with the cut in f64.
    #[must_use]
    pub(crate) fn joins(&self, dot: f64) -> bool {
        f64::from(crate::condensed::distance_f32(dot)) <= self.max_distance
    }
}

/// What a pair pass reports besides its edges.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct PairStats {
    /// Pairs whose coarse similarity fell inside the guard band and were decided exactly.
    pub band_pairs: u64,
}

/// Something that finds every pair of kept rows joined by the cut.
pub trait PairSource {
    /// Calls `sink.edge(i, j)`, `i < j`, for every pair of `rows` that `cut` joins, each pair at
    /// most once, and no other.
    ///
    /// # Errors
    ///
    /// [`ClusterError::Internal`] when the source cannot lay out its work.
    fn edges(
        &mut self,
        rows: &Normalised<'_>,
        cut: Cut,
        sink: &mut impl PairSink,
    ) -> Result<PairStats, ClusterError>;
}

/// Union-find with path halving and union by size
/// (<https://en.wikipedia.org/wiki/Disjoint-set_data_structure>).
#[derive(Debug, Clone)]
pub(crate) struct Components {
    parent: Vec<usize>,
    size: Vec<usize>,
}

impl Components {
    /// `n` singletons.
    #[must_use]
    pub(crate) fn new(n: usize) -> Self {
        Self {
            parent: (0..n).collect(),
            size: vec![1; n],
        }
    }

    /// The representative of `x`'s component.
    pub(crate) fn find(&mut self, mut x: usize) -> usize {
        while self.parent[x] != x {
            self.parent[x] = self.parent[self.parent[x]];
            x = self.parent[x];
        }
        x
    }

    /// The components as lists of members, each in ascending order, ordered by smallest member.
    pub(crate) fn groups(&mut self) -> Vec<Vec<usize>> {
        let mut index = vec![usize::MAX; self.parent.len()];
        let mut groups: Vec<Vec<usize>> = Vec::new();
        for x in 0..self.parent.len() {
            let root = self.find(x);
            if index[root] == usize::MAX {
                index[root] = groups.len();
                groups.push(Vec::new());
            }
            groups[index[root]].push(x);
        }
        groups
    }
}

impl PairSink for Components {
    fn edge(&mut self, i: usize, j: usize) {
        let (mut a, mut b) = (self.find(i), self.find(j));
        if a == b {
            return;
        }
        if self.size[a] < self.size[b] {
            std::mem::swap(&mut a, &mut b);
        }
        self.parent[b] = a;
        self.size[a] += self.size[b];
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn edges_join_and_groups_are_ordered() {
        let mut c = Components::new(6);
        c.edge(4, 1);
        c.edge(1, 5);
        c.edge(2, 3);
        c.edge(4, 5);
        assert_eq!(c.groups(), [vec![0], vec![1, 4, 5], vec![2, 3]]);
    }

    #[test]
    fn the_cut_agrees_with_v070_arithmetic() {
        let cut = Cut::new(0.75);
        assert_eq!(cut.max_distance, 0.25);
        assert!(cut.joins(0.75));
        assert!(!cut.joins(0.7499));
        // The f32 distance of a cosine of 0.6 is 0.39999998, under the f64 cut 0.4; of 0.5999999,
        // 0.4000001, over it.
        assert!(Cut::new(0.6).joins(0.6));
        assert!(!Cut::new(0.6).joins(0.599_999_9));
    }

    #[test]
    fn the_cosine_inverts_the_distance() {
        assert_eq!(Cut::new(0.75).cosine(), 0.75);
    }
}
