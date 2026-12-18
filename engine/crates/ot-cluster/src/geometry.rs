//! What the Python code recomputes for each cluster today (`cluster_geometry_scores` in
//! `backend/app/services/clustering/centroids.py`): the tightest pair and the mean cosine of the
//! members to the cluster centroid.

use crate::normalise::Normalised;

/// The numbers a cluster record stores.
#[derive(Debug, Clone, PartialEq)]
pub struct ClusterGeometry {
    /// The cluster's label in the reply.
    pub label: u32,
    /// Members, invalid rows included.
    pub size: u32,
    /// Smallest pairwise cosine among the members; 1.0 for a cluster of one.
    pub min_cosine: f64,
    /// Mean cosine of the members to the L2-normalised mean of their unit vectors; 1.0 for a
    /// cluster of one.
    pub mean_cosine_to_centroid: f64,
}

/// A cluster of one row (or of a row that is not a usable vector).
#[must_use]
pub(crate) fn singleton(label: u32) -> ClusterGeometry {
    ClusterGeometry {
        label,
        size: 1,
        min_cosine: 1.0,
        mean_cosine_to_centroid: 1.0,
    }
}

/// The geometry of a cluster of kept rows `members` (two or more) whose largest pairwise distance
/// is `max_height`. In complete linkage that height is exactly the distance of the loosest pair,
/// so the tightest cosine needs no second pass over the pairs.
#[must_use]
pub(crate) fn of_members(
    label: u32,
    rows: &Normalised<'_>,
    members: &[usize],
    max_height: f32,
) -> ClusterGeometry {
    let mut sum = vec![0.0_f64; rows.dim()];
    let units: Vec<Vec<f64>> = members.iter().map(|&k| rows.unit_f64(k)).collect();
    for unit in &units {
        for (acc, x) in sum.iter_mut().zip(unit) {
            *acc += x;
        }
    }
    // The app clamps the centroid's norm at 1e-8 before dividing.
    let norm = sum.iter().map(|x| x * x).sum::<f64>().sqrt().max(1e-8);
    let mean = units
        .iter()
        .map(|unit| {
            unit.iter()
                .zip(&sum)
                .map(|(x, c)| x * c / norm)
                .sum::<f64>()
        })
        .sum::<f64>()
        / members.len() as f64;
    ClusterGeometry {
        label,
        size: u32::try_from(members.len()).unwrap_or(u32::MAX),
        min_cosine: (1.0 - f64::from(max_height)).clamp(-1.0, 1.0),
        mean_cosine_to_centroid: mean,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn two_orthogonal_members_sit_at_the_centroid_angle() {
        let raw = [1.0, 0.0, 0.0, 1.0];
        let (rows, _) = Normalised::new(&raw, 2, &[0, 1]);
        let g = of_members(3, &rows, &[0, 1], 1.0);
        assert_eq!(g.label, 3);
        assert_eq!(g.size, 2);
        assert_eq!(g.min_cosine, 0.0);
        assert!((g.mean_cosine_to_centroid - std::f64::consts::FRAC_1_SQRT_2).abs() < 1e-12);
    }

    #[test]
    fn identical_members_have_cosine_one() {
        let raw = [2.0, 0.0, 5.0, 0.0, 0.5, 0.0];
        let (rows, _) = Normalised::new(&raw, 2, &[0, 1, 2]);
        let g = of_members(0, &rows, &[0, 1, 2], 0.0);
        assert_eq!(g.min_cosine, 1.0);
        assert!((g.mean_cosine_to_centroid - 1.0).abs() < 1e-12);
    }

    #[test]
    fn a_singleton_scores_one() {
        let g = singleton(7);
        assert_eq!(
            (g.size, g.min_cosine, g.mean_cosine_to_centroid),
            (1, 1.0, 1.0)
        );
    }
}
