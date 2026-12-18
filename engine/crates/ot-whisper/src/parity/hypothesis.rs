//! `ot-parity-hyp/v1` documents: one engine's words for one recording, read by the Python scorers.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::Serialize;

use super::ParityError;

/// The schema name `scripts/bench/score_asr_parity.py` accepts
pub(crate) const HYPOTHESIS_SCHEMA: &str = "ot-parity-hyp/v1";

/// One hypothesis word with times in seconds from the start of the recording
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct HypothesisWord {
    /// The word as the engine emitted it, without surrounding spaces
    pub w: String,
    /// Start time
    pub start: f64,
    /// End time
    pub end: f64,
    /// Speaker label, if the engine assigned one
    pub speaker: Option<String>,
    /// Word probability, if the engine has one
    #[serde(skip_serializing_if = "Option::is_none")]
    pub p: Option<f64>,
}

/// One engine's words for one recording
#[derive(Debug, Clone, PartialEq)]
pub struct Hypothesis {
    /// Recording id, the file name of the document
    pub recording_id: String,
    /// System label, the directory of the document
    pub system: String,
    /// Free-form facts about the run (model, beam, commit)
    pub system_meta: BTreeMap<String, serde_json::Value>,
    /// sha256 of the audio the words were decoded from
    pub audio_sha256: Option<String>,
    /// Audio duration in seconds
    pub duration_s: Option<f64>,
    /// The words, in time order
    pub words: Vec<HypothesisWord>,
}

#[derive(Serialize)]
struct Document<'a> {
    audio_sha256: &'a Option<String>,
    duration_s: Option<f64>,
    recording_id: &'a str,
    schema: &'static str,
    system: &'a str,
    system_meta: &'a BTreeMap<String, serde_json::Value>,
    turns: [(); 0],
    words: &'a [HypothesisWord],
}

fn usable_name(id: &str) -> Result<(), ParityError> {
    let bad = id.is_empty() || id == "." || id == ".." || id.contains(['/', '\\', '\0']);
    if bad {
        return Err(ParityError::BadRecordingId(id.to_owned()));
    }
    Ok(())
}

impl Hypothesis {
    /// The JSON text, validated the way the scorer's loader validates it
    ///
    /// # Errors
    ///
    /// When an id could escape its directory, a word time is not finite or ends before it starts,
    /// or the duration is not finite
    pub fn to_json(&self) -> Result<String, ParityError> {
        usable_name(&self.recording_id)?;
        usable_name(&self.system)?;
        for (index, word) in self.words.iter().enumerate() {
            let finite = word.start.is_finite() && word.end.is_finite();
            let reason = if !finite {
                Some("a time is not a finite number")
            } else if word.end < word.start {
                Some("ends before it starts")
            } else {
                None
            };
            if let Some(reason) = reason {
                return Err(ParityError::BadWord {
                    index,
                    reason: reason.to_owned(),
                });
            }
        }
        let duration_s = self.duration_s.filter(|d| d.is_finite());
        let document = Document {
            audio_sha256: &self.audio_sha256,
            duration_s,
            recording_id: &self.recording_id,
            schema: HYPOTHESIS_SCHEMA,
            system: &self.system,
            system_meta: &self.system_meta,
            turns: [],
            words: &self.words,
        };
        let mut text = serde_json::to_string_pretty(&document).map_err(ParityError::Json)?;
        text.push('\n');
        Ok(text)
    }

    /// Writes `<out_dir>/<system>/<recording_id>.json` and returns that path
    ///
    /// # Errors
    ///
    /// As [`Hypothesis::to_json`], or when the directory or file cannot be written
    pub fn write_to(&self, out_dir: &Path) -> Result<PathBuf, ParityError> {
        let text = self.to_json()?;
        let dir = out_dir.join(&self.system);
        std::fs::create_dir_all(&dir).map_err(|source| ParityError::Io {
            path: dir.clone(),
            source,
        })?;
        let path = dir.join(format!("{}.json", self.recording_id));
        std::fs::write(&path, text).map_err(|source| ParityError::Io {
            path: path.clone(),
            source,
        })?;
        Ok(path)
    }
}
