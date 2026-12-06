//! Complete linkage through `kodama`.
//!
//! `kodama::linkage` runs Mullner's nearest-neighbour-chain algorithm (O(n^2) time, the condensed
//! matrix modified in place) and labels clusters as scipy does: the observations are `0..n` and
//! step `i` creates cluster `n + i`
//! (<https://docs.rs/kodama/0.3.0/kodama/fn.linkage.html>). Complete linkage updates a distance
//! by taking a maximum, so every height is a value of the input matrix, not a computed one.

use kodama::{Dendrogram, Method, linkage};

/// The complete-linkage dendrogram of `n` observations over their condensed `distances`, which
/// the call overwrites. `kodama` infers the observation count from the matrix length, so a
/// matrix of fewer than two observations (no entries) is answered here: no steps.
#[must_use]
pub fn complete(distances: &mut [f32], n: usize) -> Dendrogram<f32> {
    if n < 2 {
        return Dendrogram::new(n);
    }
    linkage(distances, n, Method::Complete)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fewer_than_two_observations_have_no_steps() {
        assert_eq!(complete(&mut [], 0).observations(), 0);
        let z = complete(&mut [], 1);
        assert_eq!((z.observations(), z.len()), (1, 0));
    }

    #[test]
    fn heights_are_the_largest_pairwise_distance() {
        // 0-1 close, 2-3 close, the pairs far apart; distances in scipy order.
        let mut d = [0.1, 0.8, 0.9, 0.7, 0.85, 0.2];
        let z = complete(&mut d, 4);
        let heights: Vec<f32> = z.steps().iter().map(|s| s.dissimilarity).collect();
        assert_eq!(heights, [0.1, 0.2, 0.9]);
    }
}
