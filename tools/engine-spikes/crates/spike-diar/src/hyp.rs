//! `ot-parity-hyp/v1` documents for diarization-only systems: no words, only speaker turns, so
//! `scripts/bench/score_diar_parity.py` can score a speakrs run exactly as it scores the sidecar.
//!
//! Schema (measurement plan §3.0): `schema`, `recording_id`, `system`, `system_meta`, `audio_sha256`,
//! `duration_s`, `words` (empty here) and `turns[{start, end, speaker}]`.

use serde::Serialize;

/// Schema tag the scorers check.
pub const HYP_SCHEMA: &str = "ot-parity-hyp/v1";

/// One hypothesis turn.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct HypTurn {
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// Speaker label (`SPEAKER_00`).
    pub speaker: String,
}

/// Provenance of the system that produced the turns.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct SystemMeta {
    /// Always `speakrs`.
    pub diarization_provider: &'static str,
    /// Crate version pinned in the workspace.
    pub diarization_version: &'static str,
    /// Execution mode label (`cuda`, `cuda-fast`).
    pub mode: String,
    /// Segmentation arithmetic.
    pub segmentation_math: String,
    /// Embedding arithmetic.
    pub embedding_math: String,
}

/// A diarization-only hypothesis for one recording.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Hypothesis {
    /// Always [`HYP_SCHEMA`].
    pub schema: &'static str,
    /// Corpus recording id.
    pub recording_id: String,
    /// System label, for example `speakrs-cuda-tf32`.
    pub system: String,
    /// Provenance.
    pub system_meta: SystemMeta,
    /// Hash of the scored audio file, copied from the corpus manifest.
    pub audio_sha256: String,
    /// Audio length in seconds.
    pub duration_s: f64,
    /// Always empty: diarization only.
    pub words: Vec<serde_json::Value>,
    /// Speaker turns.
    pub turns: Vec<HypTurn>,
}

impl Hypothesis {
    /// Build a hypothesis from turns.
    #[must_use]
    pub fn new(
        recording_id: &str,
        system: String,
        system_meta: SystemMeta,
        audio_sha256: &str,
        duration_s: f64,
        turns: Vec<HypTurn>,
    ) -> Self {
        Self {
            schema: HYP_SCHEMA,
            recording_id: recording_id.to_owned(),
            system,
            system_meta,
            audio_sha256: audio_sha256.to_owned(),
            duration_s,
            words: Vec::new(),
            turns,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn serialises_the_fields_the_scorer_reads() {
        let meta = SystemMeta {
            diarization_provider: "speakrs",
            diarization_version: "0.8.1",
            mode: "cuda".into(),
            segmentation_math: "fp32".into(),
            embedding_math: "tf32".into(),
        };
        let turns = vec![HypTurn {
            start: 0.8,
            end: 4.1,
            speaker: "SPEAKER_00".into(),
        }];
        let hyp = Hypothesis::new(
            "ES2004a",
            "speakrs-cuda-tf32".into(),
            meta,
            "ab",
            1049.2,
            turns,
        );
        let value = serde_json::to_value(&hyp).unwrap();
        assert_eq!(value["schema"], "ot-parity-hyp/v1");
        assert_eq!(value["recording_id"], "ES2004a");
        assert_eq!(value["words"], serde_json::json!([]));
        assert_eq!(value["turns"][0]["speaker"], "SPEAKER_00");
        assert_eq!(value["system_meta"]["embedding_math"], "tf32");
    }
}
