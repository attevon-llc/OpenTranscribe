//! The parity corpus manifests (`docs/results/benchmark-corpus/parity_*.json`, `corpus.json` shape).
//!
//! `filename` is a sub-path under `--audio-dir`; `reference_rttm` (corpora with references only)
//! is a sub-path under the same directory.

use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::error::{Result, SpikeError};

/// One recording in a manifest. Unknown fields are ignored.
#[derive(Debug, Clone, Deserialize)]
pub struct Recording {
    /// Corpus recording id (`ES2004a`, `0.5h_1899s`).
    pub recording_id: String,
    /// Audio path relative to the audio directory.
    pub filename: String,
    /// Duration in seconds.
    pub duration_s: f64,
    /// Content hash of the audio file.
    pub sha256: String,
    /// Reference RTTM relative to the audio directory, when the corpus has one.
    #[serde(default)]
    pub reference_rttm: Option<String>,
    /// Corpus the recording belongs to (`ami`, `icsi`, `ladder`), when the manifest says.
    #[serde(default)]
    pub dataset: Option<String>,
}

/// A parity manifest.
#[derive(Debug, Clone, Deserialize)]
pub struct Manifest {
    /// The recordings, in manifest order.
    pub files: Vec<Recording>,
}

impl Manifest {
    /// Read a manifest file.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Io`] or [`SpikeError::Json`].
    pub fn load(path: &Path) -> Result<Self> {
        let bytes = std::fs::read(path).map_err(|source| SpikeError::Io {
            op: "read",
            path: path.to_path_buf(),
            source,
        })?;
        serde_json::from_slice(&bytes).map_err(|source| SpikeError::Json {
            context: path.display().to_string(),
            source,
        })
    }
}

impl Recording {
    /// Absolute audio path under `audio_dir`.
    #[must_use]
    pub fn audio_path(&self, audio_dir: &Path) -> PathBuf {
        audio_dir.join(&self.filename)
    }

    /// Absolute reference RTTM path under `audio_dir`, when the recording has one.
    #[must_use]
    pub fn rttm_path(&self, audio_dir: &Path) -> Option<PathBuf> {
        self.reference_rttm
            .as_ref()
            .map(|rttm| audio_dir.join(rttm))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_corpus_shape_and_ignores_extra_fields() {
        let json = r#"{"version":"x","files":[
            {"uuid":"u","recording_id":"EN2002a","filename":"ami/audio/EN2002a.wav",
             "duration_s":2142.709,"sha256":"ab","dataset":"ami",
             "reference_rttm":"ami/references/EN2002a.rttm"},
            {"recording_id":"0.5h","filename":"0.5h_1899s.wav","duration_s":1899.0,"sha256":"cd"}]}"#;
        let manifest: Manifest = serde_json::from_str(json).unwrap();
        let dir = Path::new("/data");
        assert_eq!(
            manifest.files[0].audio_path(dir),
            Path::new("/data/ami/audio/EN2002a.wav")
        );
        assert_eq!(
            manifest.files[0].rttm_path(dir).unwrap(),
            Path::new("/data/ami/references/EN2002a.rttm")
        );
        assert!(manifest.files[1].rttm_path(dir).is_none());
        assert_eq!(manifest.files[0].dataset.as_deref(), Some("ami"));
        assert_eq!(manifest.files[1].dataset, None);
    }
}
