//! `ot-parity-hyp/v1`: one hypothesis JSON per recording, the input of the L0-B parity scorers.
//! The schema is fixed in `docs/design/v080_opt_wave0_baseline_and_gates_plan.md` §3.0.

use std::path::Path;

use serde::{Deserialize, Serialize};

/// Schema tag.
pub const SCHEMA: &str = "ot-parity-hyp/v1";

/// One hypothesis word.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HypWord {
    /// The word text, punctuation included.
    pub w: String,
    /// Start in seconds, `null` when the engine gave no time.
    pub start: Option<f64>,
    /// End in seconds, `null` when the engine gave no time.
    pub end: Option<f64>,
    /// Speaker label; `null` for ASR-only spikes.
    pub speaker: Option<String>,
    /// Word probability or confidence.
    pub p: Option<f32>,
}

/// One diarization turn.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HypTurn {
    /// Start in seconds.
    pub start: f64,
    /// End in seconds.
    pub end: f64,
    /// Speaker label.
    pub speaker: String,
}

/// A whole-recording hypothesis.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Hyp {
    /// Always [`SCHEMA`].
    pub schema: String,
    /// Recording id from the corpus manifest.
    pub recording_id: String,
    /// System label, e.g. `spike-parakeet-v2`.
    pub system: String,
    /// Free-form provenance (`commit`, `asr_provider`, `asr_model`, ...).
    pub system_meta: serde_json::Value,
    /// SHA-256 of the audio file.
    pub audio_sha256: String,
    /// Audio duration in seconds.
    pub duration_s: f64,
    /// Words in time order.
    pub words: Vec<HypWord>,
    /// Turns; empty for ASR-only spikes.
    pub turns: Vec<HypTurn>,
}

impl Hyp {
    /// An ASR-only hypothesis (no speakers, no turns).
    #[must_use]
    pub fn asr_only(
        recording_id: &str,
        system: &str,
        system_meta: serde_json::Value,
        audio_sha256: &str,
        duration_s: f64,
        words: Vec<HypWord>,
    ) -> Self {
        Self {
            schema: SCHEMA.to_owned(),
            recording_id: recording_id.to_owned(),
            system: system.to_owned(),
            system_meta,
            audio_sha256: audio_sha256.to_owned(),
            duration_s,
            words,
            turns: Vec::new(),
        }
    }

    /// Writes `<dir>/<recording_id>.json`, creating `dir`.
    ///
    /// # Errors
    /// I/O or serialisation failure.
    pub fn write_into(&self, dir: &Path) -> std::io::Result<()> {
        std::fs::create_dir_all(dir)?;
        let json = serde_json::to_string_pretty(self).map_err(std::io::Error::other)?;
        std::fs::write(dir.join(format!("{}.json", self.recording_id)), json + "\n")
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn hyp_serialises_to_the_fixed_schema() {
        let hyp = Hyp::asr_only(
            "ES2004a",
            "spike-parakeet-v2",
            json!({"asr_model": "parakeet-tdt-0.6b-v2"}),
            "abc",
            12.5,
            vec![HypWord {
                w: "okay".into(),
                start: Some(1.23),
                end: Some(1.51),
                speaker: None,
                p: Some(0.93),
            }],
        );
        let value = serde_json::to_value(&hyp).unwrap();
        assert_eq!(value["schema"], "ot-parity-hyp/v1");
        assert_eq!(value["words"][0]["w"], "okay");
        assert!(value["words"][0]["speaker"].is_null());
        assert_eq!(value["turns"], json!([]));
        let back: Hyp = serde_json::from_value(value).unwrap();
        assert_eq!(back, hyp);
    }

    #[test]
    fn write_into_names_the_file_after_the_recording() {
        let dir = std::env::temp_dir().join(format!("spike-hyp-{}", std::process::id()));
        let hyp = Hyp::asr_only("R9", "s", json!({}), "h", 1.0, Vec::new());
        hyp.write_into(&dir).unwrap();
        assert!(dir.join("R9.json").is_file());
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
