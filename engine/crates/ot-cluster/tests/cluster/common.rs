//! Shared by the integration tests: label helpers.

/// Renumbers `labels` by first appearance, the numbering of `cluster_complete` over id-sorted
/// rows and of `scripts/speaker_bank/cluster_oracle.py`.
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
