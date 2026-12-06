//! scipy's `fcluster(Z, t, criterion="distance")`, on a `kodama` dendrogram.
//!
//! A node forms a flat cluster when the **largest merge height anywhere in its subtree** is at
//! most `t`
//! (<https://docs.scipy.org/doc/scipy/reference/generated/scipy.cluster.hierarchy.fcluster.html>,
//! criterion `distance`: "Forms flat clusters so that the original observations in each flat
//! cluster have no greater a cophenetic distance than t"). speakrs instead tests the node's own
//! height; for a monotone dendrogram (complete linkage) the two agree, for centroid linkage
//! they do not (plan section A.3.3), and this is the rule the oracle applies.

use kodama::Dendrogram;

use crate::ClusterError;

/// Flat clusters of a dendrogram.
#[derive(Debug, Clone, PartialEq)]
pub struct Flat {
    /// Cluster index of each observation, `0..max_height.len()`, numbered in no particular order.
    pub labels: Vec<u32>,
    /// Largest merge height inside each cluster; 0 for a singleton.
    pub max_height: Vec<f32>,
}

const NONE: u32 = u32::MAX;

/// Cuts `dendrogram` at `max_distance`, compared in f64 against the f32 heights widened, as scipy
/// does (it converts the condensed matrix to double before linkage).
///
/// # Errors
///
/// [`ClusterError::MalformedDendrogram`] when a step merges a cluster created at or after it.
pub fn flat_cut(dendrogram: &Dendrogram<f32>, max_distance: f64) -> Result<Flat, ClusterError> {
    let n = dendrogram.observations();
    let steps = dendrogram.steps();
    let mut subtree_max = vec![0.0_f32; n + steps.len()];
    for (i, step) in steps.iter().enumerate() {
        let node = n + i;
        if step.cluster1 >= node || step.cluster2 >= node {
            return Err(ClusterError::MalformedDendrogram { step: i });
        }
        subtree_max[node] = step
            .dissimilarity
            .max(subtree_max[step.cluster1])
            .max(subtree_max[step.cluster2]);
    }

    let mut cluster = vec![NONE; n + steps.len()];
    let mut max_height: Vec<f32> = Vec::new();
    // Parents come after their children, so the reverse order visits a parent first.
    for i in (0..steps.len()).rev() {
        let node = n + i;
        if cluster[node] == NONE && f64::from(subtree_max[node]) <= max_distance {
            cluster[node] = next_id(&max_height)?;
            max_height.push(subtree_max[node]);
        }
        if cluster[node] != NONE {
            cluster[steps[i].cluster1] = cluster[node];
            cluster[steps[i].cluster2] = cluster[node];
        }
    }
    let mut labels = Vec::with_capacity(n);
    for leaf in cluster.iter_mut().take(n) {
        if *leaf == NONE {
            *leaf = next_id(&max_height)?;
            max_height.push(0.0);
        }
        labels.push(*leaf);
    }
    Ok(Flat { labels, max_height })
}

fn next_id(existing: &[f32]) -> Result<u32, ClusterError> {
    u32::try_from(existing.len()).map_err(|_| ClusterError::Internal("more than 2^32 clusters"))
}

#[cfg(test)]
mod tests {
    use kodama::Step;

    use super::*;

    fn dendrogram(observations: usize, steps: &[(usize, usize, f32, usize)]) -> Dendrogram<f32> {
        let mut z = Dendrogram::new(observations);
        for &(a, b, h, size) in steps {
            z.push(Step::new(a, b, h, size));
        }
        z
    }

    /// Three points A, B, C where C lies 0.8746 from the A-B centroid and A-B are 1.0 apart:
    /// centroid linkage merges A-B at 1.0, then C at 0.8746, an inversion. scipy 1.18.1 gives
    /// `fcluster(Z, 0.9, "distance") == [1, 2, 3]` (plan section A.3.3).
    fn inversion() -> Dendrogram<f32> {
        dendrogram(3, &[(0, 1, 1.0, 2), (2, 3, 0.8746, 3)])
    }

    #[test]
    fn an_inversion_is_cut_by_the_subtree_maximum_not_the_root_height() {
        let flat = flat_cut(&inversion(), 0.9).unwrap();
        assert_eq!(flat.max_height.len(), 3, "the root-height rule gives 1");
        let mut distinct = flat.labels.clone();
        distinct.sort_unstable();
        distinct.dedup();
        assert_eq!(distinct.len(), 3);
        assert!(flat.max_height.iter().all(|&h| h == 0.0));
    }

    #[test]
    fn the_inversion_joins_once_the_cut_clears_its_largest_height() {
        let flat = flat_cut(&inversion(), 1.0).unwrap();
        assert_eq!(flat.labels, [0, 0, 0]);
        assert_eq!(flat.max_height, [1.0]);
    }

    #[test]
    fn a_height_equal_to_the_cut_is_inside() {
        let z = dendrogram(2, &[(0, 1, 0.25, 2)]);
        assert_eq!(flat_cut(&z, 0.25).unwrap().labels, [0, 0]);
        assert_eq!(flat_cut(&z, 0.249_999).unwrap().labels.len(), 2);
        let two = flat_cut(&z, 0.249_999).unwrap();
        assert_ne!(two.labels[0], two.labels[1]);
    }

    #[test]
    fn the_cut_widens_the_height_to_f64_like_scipy() {
        // 0.4 as f32 is 0.4000000059604645, above the f64 0.4 scipy compares it with.
        let z = dendrogram(2, &[(0, 1, 0.4_f32, 2)]);
        let flat = flat_cut(&z, 1.0 - 0.6).unwrap();
        assert_ne!(flat.labels[0], flat.labels[1]);
    }

    #[test]
    fn a_single_observation_is_one_singleton() {
        let flat = flat_cut(&Dendrogram::new(1), 0.5).unwrap();
        assert_eq!(flat.labels, [0]);
        assert_eq!(flat.max_height, [0.0]);
    }

    #[test]
    fn a_step_that_merges_a_later_cluster_is_refused() {
        let z = dendrogram(2, &[(0, 2, 0.1, 2)]);
        assert_eq!(
            flat_cut(&z, 1.0),
            Err(ClusterError::MalformedDendrogram { step: 0 })
        );
    }
}
