//! The model manifest, `ot-whisper-manifest/v1` (plan section 5.6).
//!
//! Everything about a Whisper variant that the runtime reads is data in this file, written once
//! by [`crate::export`] beside the weights: dimensions, mel bins, layer counts, the vocabulary
//! size, the alignment heads of `generation_config.json`, the suppression lists, the special
//! token ids, the mel filterbank parameters, where the weights came from, and a sha256 per
//! tensor. Nothing is keyed on a model name, so a fine-tune with its own heads (CrisperWhisper)
//! is one more manifest, not one more code path.
//!
//! Field names follow the Hugging Face `WhisperConfig` and `GenerationConfig` where one exists
//! (<https://huggingface.co/docs/transformers/v5.10.4/en/model_doc/whisper#transformers.WhisperConfig>).

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};
use thiserror::Error;

use crate::vocab::{SpecialTokens, VocabError};

/// The format string every manifest carries.
pub const MANIFEST_FORMAT: &str = "ot-whisper-manifest/v1";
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
    /// The special token ids are not in Whisper's order.
    #[error(transparent)]
    Vocab(#[from] VocabError),
}

/// The model's dimensions, as `WhisperConfig` names them.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Dims {
    /// Mel bins of the input features (80, or 128 from large-v3 on).
    pub num_mel_bins: usize,
    /// Encoder positions after the stride-2 convolution (1,500).
    pub max_source_positions: usize,
    /// Decoder positions (448).
    pub max_target_positions: usize,
    /// Model width.
    pub d_model: usize,
    /// Encoder layers.
    pub encoder_layers: usize,
    /// Decoder layers.
    pub decoder_layers: usize,
    /// Encoder attention heads.
    pub encoder_attention_heads: usize,
    /// Decoder attention heads.
    pub decoder_attention_heads: usize,
    /// Encoder MLP width.
    pub encoder_ffn_dim: usize,
    /// Decoder MLP width.
    pub decoder_ffn_dim: usize,
    /// Vocabulary size, timestamp tokens included.
    pub vocab_size: usize,
}

impl Dims {
    /// Input frames of one window: two per encoder position (the second convolution has stride 2).
    #[must_use]
    pub fn input_frames(&self) -> usize {
        2 * self.max_source_positions
    }

    /// Width of one encoder attention head.
    #[must_use]
    pub fn encoder_head_dim(&self) -> usize {
        self.d_model / self.encoder_attention_heads.max(1)
    }

    /// Width of one decoder attention head.
    #[must_use]
    pub fn decoder_head_dim(&self) -> usize {
        self.d_model / self.decoder_attention_heads.max(1)
    }

    fn validate(&self) -> Result<(), ManifestError> {
        let positive = [
            self.num_mel_bins,
            self.max_source_positions,
            self.max_target_positions,
            self.d_model,
            self.encoder_layers,
            self.decoder_layers,
            self.encoder_attention_heads,
            self.decoder_attention_heads,
            self.encoder_ffn_dim,
            self.decoder_ffn_dim,
            self.vocab_size,
        ];
        if positive.contains(&0) {
            return Err(ManifestError::Invalid("a dimension is zero".into()));
        }
        if !self.d_model.is_multiple_of(self.encoder_attention_heads)
            || !self.d_model.is_multiple_of(self.decoder_attention_heads)
        {
            return Err(ManifestError::Invalid(
                "d_model is not a multiple of the head count".into(),
            ));
        }
        Ok(())
    }
}

/// Special token ids, read from `generation_config.json` and the tokenizer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct TokenIds {
    /// `<|endoftext|>`.
    pub eot: u32,
    /// `<|startoftranscript|>` (`decoder_start_token_id`).
    pub sot: u32,
    /// `<|startofprev|>` (`prev_sot_token_id`).
    pub sot_prev: u32,
    /// `<|startoflm|>`.
    pub sot_lm: u32,
    /// `<|nospeech|>`, or `<|nocaptions|>` in older vocabularies.
    pub no_speech: u32,
    /// `<|notimestamps|>`.
    pub no_timestamps: u32,
    /// `<|transcribe|>`.
    pub transcribe: u32,
    /// `<|translate|>`.
    pub translate: u32,
}

/// The log-mel front end, as parameters: the filterbank is Slaney-scale and Slaney-normalised
/// (`transformers.audio_utils.mel_filter_bank(norm="slaney", mel_scale="slaney")`), so these
/// numbers determine it and the device log-mel (LN-B3) builds it from them.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct MelSpec {
    /// Mel bins.
    pub n_mels: usize,
    /// FFT length (400 samples, 25 ms).
    pub n_fft: usize,
    /// Hop length (160 samples, 10 ms).
    pub hop_length: usize,
    /// Sample rate (16 kHz).
    pub sampling_rate: u32,
    /// Frames in one window (3,000, 30 s).
    pub n_frames: usize,
}

/// Where the weights came from.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Source {
    /// Hub repository, e.g. `openai/whisper-large-v3-turbo`.
    pub repository: String,
    /// Hub revision (commit) of the snapshot.
    pub revision: String,
    /// SPDX licence id of the weights.
    pub license: String,
}

/// Storage type of the exported weights.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum WeightDtype {
    /// FP16, rounded to nearest even: the production format.
    F16,
    /// FP32: the oracle mode.
    F32,
    /// The encoder's layer products ([`crate::layout::int8_products`]) as INT8 with an FP32
    /// scale per output row ([`crate::quant`]), every other tensor FP16: the W8A8 encoder of
    /// the quantization plan (`docs/design/v080_quantization_plan.md` section 5.2). CUDA lane
    /// only.
    I8,
}

/// One stored tensor.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TensorEntry {
    /// Shape, row-major.
    pub shape: Vec<usize>,
    /// sha256 of the stored little-endian bytes, lower-case hex.
    pub sha256: String,
}

/// An exported model's manifest.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Manifest {
    /// Always [`MANIFEST_FORMAT`].
    pub format: String,
    /// Dimensions.
    pub dims: Dims,
    /// `(decoder layer, head)` pairs whose cross-attention gives word timing.
    pub alignment_heads: Vec<[usize; 2]>,
    /// Special token ids.
    pub tokens: TokenIds,
    /// Language code (`en`) to token id.
    pub languages: BTreeMap<String, u32>,
    /// Ids suppressed at every step (`suppress_tokens`).
    pub suppress_tokens: Vec<u32>,
    /// Ids suppressed at the first sampled position (`begin_suppress_tokens`).
    pub begin_suppress_tokens: Vec<u32>,
    /// The front end.
    pub mel: MelSpec,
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

    /// Checks the format string, the dimensions, the heads and the token layout.
    ///
    /// # Errors
    ///
    /// [`ManifestError::Invalid`] or [`ManifestError::Vocab`] on the first inconsistency.
    pub fn validate(&self) -> Result<(), ManifestError> {
        if self.format != MANIFEST_FORMAT {
            return Err(ManifestError::Invalid(format!(
                "format is `{}`, expected `{MANIFEST_FORMAT}`",
                self.format
            )));
        }
        self.dims.validate()?;
        if self.mel.n_mels != self.dims.num_mel_bins {
            return Err(ManifestError::Invalid("mel bins disagree".into()));
        }
        if self.alignment_heads.is_empty() {
            return Err(ManifestError::Invalid("no alignment heads".into()));
        }
        let (layers, heads) = (self.dims.decoder_layers, self.dims.decoder_attention_heads);
        if let Some([l, h]) = self
            .alignment_heads
            .iter()
            .find(|[l, h]| *l >= layers || *h >= heads)
        {
            return Err(ManifestError::Invalid(format!(
                "alignment head ({l}, {h}) is outside {layers} layers x {heads} heads"
            )));
        }
        self.special_tokens()?;
        Ok(())
    }

    /// The ids the search rules need.
    ///
    /// # Errors
    ///
    /// [`ManifestError::Vocab`] when the ids are out of Whisper's order.
    pub fn special_tokens(&self) -> Result<SpecialTokens, ManifestError> {
        let vocab = u32::try_from(self.dims.vocab_size)
            .map_err(|_| ManifestError::Invalid("vocabulary too large".into()))?;
        let t = self.tokens;
        Ok(SpecialTokens::new(
            t.eot,
            t.sot,
            t.no_speech,
            t.no_timestamps,
            vocab,
        )?)
    }
}
