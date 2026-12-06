//! The model manifest, `ot-encoder-manifest/v1`.
//!
//! Everything about a model that the runtime reads is data in this file, written once by
//! [`crate::export`] beside the weights: the family, the dimensions, the head, the longest row,
//! where the weights came from, and a sha256 per tensor. Nothing is keyed on a model name, so a
//! new BERT-family checkpoint is one more manifest, not one more code path. The provenance and
//! tensor entry types are `ot-whisper`'s (one definition for both runtimes).

use std::collections::BTreeMap;
use std::path::Path;

pub use ot_whisper::manifest::{Source, TensorEntry, WeightDtype};
use serde::{Deserialize, Serialize};
use thiserror::Error;

use crate::audio::AudioDims;
use crate::config::{Dims, Family, Relative};
use crate::head::Head;

/// The format string every manifest carries.
pub const MANIFEST_FORMAT: &str = "ot-encoder-manifest/v1";
/// File name of the manifest in an exported model directory.
pub const MANIFEST_FILE: &str = "manifest.json";
/// File name of the weights in an exported model directory.
pub const WEIGHTS_FILE: &str = "weights.safetensors";

/// A manifest that cannot be read or does not describe a model this runtime runs.
#[derive(Debug, Error)]
pub enum ManifestError {
    /// The file could not be read.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: String,
        /// The cause.
        source: std::io::Error,
    },
    /// The file is not a manifest.
    #[error("{path}: {source}")]
    Json {
        /// The file.
        path: String,
        /// The cause.
        source: serde_json::Error,
    },
    /// The manifest is readable but inconsistent.
    #[error("invalid manifest: {0}")]
    Invalid(String),
}

/// An exported model's manifest.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Manifest {
    /// Always [`MANIFEST_FORMAT`].
    pub format: String,
    /// The encoder family.
    pub family: Family,
    /// Dimensions.
    pub dims: Dims,
    /// What the model computes on top of the encoder.
    pub head: Head,
    /// The longest row the model takes, in tokens (the position table's limit, or
    /// sentence-transformers' `max_seq_length` when it is smaller). Truncation to it is the
    /// tokenizer's job (`ot-engine-text`); the runtime refuses longer rows. For an audio model
    /// it is the longest clip in samples ([`crate::audio::MAX_CLIP_SECONDS`]); the caller crops.
    pub max_seq_length: usize,
    /// The audio front end; present exactly for an audio family (wav2vec2).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub audio: Option<AudioDims>,
    /// The relative attention; present exactly for a relative family (MPNet, DeBERTa-v2).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub relative: Option<Relative>,
    /// Provenance.
    pub source: Source,
    /// Storage type of every tensor.
    pub dtype: WeightDtype,
    /// Tensor name to shape and hash, for every tensor of [`WEIGHTS_FILE`].
    pub tensors: BTreeMap<String, TensorEntry>,
}

impl Manifest {
    /// Reads and validates `dir/manifest.json`.
    ///
    /// # Errors
    ///
    /// [`ManifestError`] when the file is unreadable, not a manifest, or inconsistent.
    pub fn load(dir: &Path) -> Result<Self, ManifestError> {
        let path = dir.join(MANIFEST_FILE);
        let text = std::fs::read_to_string(&path).map_err(|source| ManifestError::Io {
            path: path.display().to_string(),
            source,
        })?;
        let manifest: Self = serde_json::from_str(&text).map_err(|source| ManifestError::Json {
            path: path.display().to_string(),
            source,
        })?;
        manifest.validate()?;
        Ok(manifest)
    }

    /// The longest row the model accepts: the backbone's limit, except that a GLiNER span model
    /// takes rows past its backbone's training length, as gliner does (DeBERTa-v3's relative
    /// attention has no position table).
    #[must_use]
    pub fn token_limit(&self) -> usize {
        match self.head {
            Head::Span { .. } => crate::export::GLINER_MAX_TOKENS,
            _ => self.dims.max_tokens(self.family),
        }
    }

    /// Checks the format string, the dimensions, the head and the row limit.
    ///
    /// # Errors
    ///
    /// [`ManifestError::Invalid`] on the first inconsistency.
    pub fn validate(&self) -> Result<(), ManifestError> {
        if self.format != MANIFEST_FORMAT {
            return Err(ManifestError::Invalid(format!(
                "format is `{}`, expected `{MANIFEST_FORMAT}`",
                self.format
            )));
        }
        self.dims
            .validate(self.family)
            .map_err(ManifestError::Invalid)?;
        self.head
            .validate(self.dims.hidden_size)
            .map_err(ManifestError::Invalid)?;
        Relative::validate(self.relative, self.family).map_err(ManifestError::Invalid)?;
        let audio_head = matches!(self.head, Head::MeanClassify { .. });
        match (&self.audio, self.family.is_audio(), audio_head) {
            (Some(audio), true, true) => audio
                .validate(self.dims.hidden_size)
                .map_err(ManifestError::Invalid)?,
            (None, false, false) => {}
            _ => {
                return Err(ManifestError::Invalid(format!(
                    "family {:?}, an audio front end {} and head {:?} do not belong together",
                    self.family,
                    if self.audio.is_some() {
                        "present"
                    } else {
                        "absent"
                    },
                    self.head
                )));
            }
        }
        let limit = self.token_limit();
        if self.max_seq_length == 0 || self.max_seq_length > limit {
            return Err(ManifestError::Invalid(format!(
                "max_seq_length {} is outside 1..={}",
                self.max_seq_length, limit
            )));
        }
        Ok(())
    }
}
