//! Shared by the integration tests: the dense reference and label helpers.

use ot_cluster::condensed::condensed_distances;
use ot_cluster::flat::flat_cut;
use ot_cluster::linkage::complete;
use ot_cluster::normalise::Normalised;

/// Renumbers `labels` by first appearance, the numbering of `cluster_complete` over id-sorted
/// rows and of `scripts/bench/speaker_bank/cluster_oracle.py`.
pub(crate) fn first_appearance(labels: &[u32]) -> Vec<u32> {
    let mut seen: Vec<u32> = Vec::new();
    labels
        .iter()
        .map(|label| {
            let at = seen.iter().position(|s| s == label).unwrap_or_else(|| {
                seen.push(*label);
                seen.len() - 1
            });
            u32::try_from(at).unwrap()
        })
        .collect()
}

/// v0.7.0's way: one condensed matrix over every usable row, one linkage, one cut. Rows must be
/// usable vectors and already in id order. Returns the labels by first appearance and the merge
/// heights of the whole dendrogram.
pub(crate) fn dense(raw: &[f32], dim: usize, min_raw_cosine: f64) -> (Vec<u32>, Vec<f32>) {
    let n = raw.len() / dim;
    let order: Vec<usize> = (0..n).collect();
    let (rows, dropped) = Normalised::new(raw, dim, &order);
    assert!(dropped.is_empty(), "the dense reference needs usable rows");
    let mut distances = condensed_distances(&rows, &order);
    let dendrogram = complete(&mut distances, n);
    let flat = flat_cut(&dendrogram, 1.0 - min_raw_cosine).unwrap();
    let heights = dendrogram.steps().iter().map(|s| s.dissimilarity).collect();
    (first_appearance(&flat.labels), heights)
}
