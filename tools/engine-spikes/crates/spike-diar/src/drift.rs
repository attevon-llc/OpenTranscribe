//! Embedding vector files (`ot-embed-vectors/v1`) and the cosine comparison between two of them.
//!
//! Both sides of the S4 comparison write this format: speakrs per math mode
//! (`spike-embed-drift --mode s4`) and the v4 vectors recorded from the v0.7.0 image.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use spike_common::stats::cosine;
use spike_common::{Result, SpikeError};

/// Schema tag of a vector file.
pub const VECTORS_SCHEMA: &str = "ot-embed-vectors/v1";

/// One system's embedding of every window, keyed by window id.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct VectorFile {
    /// Always [`VECTORS_SCHEMA`].
    pub schema: String,
    /// Which system produced the vectors (`speakrs-tf32`, `v4-sidecar`).
    pub source: String,
    /// Checkpoint identity of the producer, free-form JSON.
    #[serde(default)]
    pub checkpoint: serde_json::Value,
    /// Window id to embedding.
    pub vectors: BTreeMap<String, Vec<f32>>,
}

/// Cosine of every vector in `ours` with the same-id vector in `reference`, in id order.
///
/// # Errors
///
/// Returns [`SpikeError::Invalid`] when an id is missing from `reference` or two vectors differ
/// in length: a silently skipped window would flatter the minimum.
pub fn cosines(
    ours: &BTreeMap<String, Vec<f32>>,
    reference: &BTreeMap<String, Vec<f32>>,
) -> Result<Vec<f64>> {
    ours.iter()
        .map(|(id, vector)| {
            let other = reference.get(id).ok_or_else(|| {
                SpikeError::Invalid(format!("window {id} missing from the reference"))
            })?;
            cosine(vector, other).ok_or_else(|| {
                SpikeError::Invalid(format!(
                    "window {id}: lengths {} and {} or a zero vector",
                    vector.len(),
                    other.len()
                ))
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map(entries: &[(&str, [f32; 2])]) -> BTreeMap<String, Vec<f32>> {
        entries
            .iter()
            .map(|(id, v)| ((*id).to_owned(), v.to_vec()))
            .collect()
    }

    #[test]
    fn compares_by_id_in_id_order() {
        let ours = map(&[("b", [0.0, 1.0]), ("a", [1.0, 0.0])]);
        let reference = map(&[("a", [1.0, 0.0]), ("b", [1.0, 0.0])]);
        let values = cosines(&ours, &reference).unwrap();
        assert!((values[0] - 1.0).abs() < 1e-12); // a
        assert!(values[1].abs() < 1e-12); // b
    }

    #[test]
    fn a_missing_reference_window_is_an_error() {
        let ours = map(&[("a", [1.0, 0.0])]);
        let error = cosines(&ours, &map(&[])).unwrap_err();
        assert!(error.to_string().contains("window a"));
    }

    #[test]
    fn the_file_format_round_trips_and_defaults_the_checkpoint() {
        let json =
            r#"{"schema":"ot-embed-vectors/v1","source":"v4-sidecar","vectors":{"a":[1.0,2.0]}}"#;
        let file: VectorFile = serde_json::from_str(json).unwrap();
        assert_eq!(file.source, "v4-sidecar");
        assert!(file.checkpoint.is_null());
        assert_eq!(file.vectors["a"], vec![1.0, 2.0]);
    }
}
