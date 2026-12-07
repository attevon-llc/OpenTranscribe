//! Export a Hugging Face BERT-family, MPNet, DeBERTa-v2 or wav2vec2 snapshot (or a GLiNER
//! span model: its DeBERTa backbone and span head) to the runtime's layout and manifest.
//!
//! [`export_encoder`] is the one exporter: `ot-encoder-bench export` calls it, and the engine's
//! provisioning (FD-4) will. It reads `config.json`, the safetensors weights (one file or an
//! index of shards) and, for a sentence-transformers model, `modules.json` and its module
//! folders; applies [`crate::layout`]; rounds to the requested type (`half::f16::from_f32`,
//! round to nearest even); and returns an [`Exported`] model that is written with
//! [`Exported::write`] or used in memory through [`TensorSource`]. Pickle-only checkpoints are
//! refused with the conversion to run first (FD-4).
//!
//! It is `ot_whisper::export`'s pattern for this crate's layout; the options, the provenance
//! (`ot_whisper::export::snapshot`) and the hash helper are `ot-whisper`'s.

mod convert;
mod gliner;

pub use gliner::MAX_TOKENS as GLINER_MAX_TOKENS;
mod hf;
mod wav2vec2;

pub use wav2vec2::fold_weight_norm;

use std::borrow::Cow;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

pub use ot_whisper::export::ExportOptions;
use ot_whisper::export::snapshot::read_json;
use ot_whisper::export::{SnapshotError, hex, provenance};
use ot_whisper::manifest::{TensorEntry, WeightDtype};
use ot_whisper::st::StError;
use safetensors::{Dtype, View};
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::audio::AudioDims;
use crate::config::{Dims, Family, Relative};
use crate::head::Head;
use crate::manifest::{MANIFEST_FILE, MANIFEST_FORMAT, Manifest, ManifestError, WEIGHTS_FILE};
use crate::weights::{TensorSource, WeightsError};

/// An export that failed, with what failed.
#[derive(Debug, Error)]
pub enum ExportError {
    /// A file could not be read or written.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: PathBuf,
        /// The cause.
        source: std::io::Error,
    },
    /// A JSON file could not be parsed.
    #[error("{path}: {source}")]
    Json {
        /// The file.
        path: PathBuf,
        /// The cause.
        source: serde_json::Error,
    },
    /// A weights file could not be read.
    #[error(transparent)]
    Weights(#[from] StError),
    /// The weights could not be written.
    #[error("writing weights: {0}")]
    Write(#[from] safetensors::SafeTensorError),
    /// The snapshot is not a model this runtime runs.
    #[error("unsupported checkpoint: {0}")]
    Unsupported(String),
    /// The snapshot is inconsistent.
    #[error("invalid checkpoint: {0}")]
    Invalid(String),
    /// The manifest the export would write is invalid.
    #[error(transparent)]
    Manifest(#[from] ManifestError),
}

impl From<SnapshotError> for ExportError {
    fn from(e: SnapshotError) -> Self {
        match e {
            SnapshotError::Io { path, source } => Self::Io { path, source },
            SnapshotError::Json { path, source } => Self::Json { path, source },
            SnapshotError::File(source) => Self::Weights(source),
            SnapshotError::MissingTensor(_) | SnapshotError::Provenance(_) => {
                Self::Invalid(e.to_string())
            }
        }
    }
}

/// One stored tensor: its little-endian bytes and the `f32` values they hold.
#[derive(Debug, Clone)]
struct Stored {
    dtype: Dtype,
    shape: Vec<usize>,
    bytes: Vec<u8>,
    values: Vec<f32>,
}

impl Stored {
    /// The tensor in `dtype`; INT8 is the Whisper encoder's storage (`ot_whisper::quant`), not an
    /// encoder export's.
    fn new(dtype: WeightDtype, shape: Vec<usize>, values: &[f32]) -> Result<Self, ExportError> {
        Ok(match dtype {
            WeightDtype::F32 => Self {
                dtype: Dtype::F32,
                shape,
                bytes: values.iter().flat_map(|v| v.to_le_bytes()).collect(),
                values: values.to_vec(),
            },
            WeightDtype::F16 => {
                let halves: Vec<half::f16> =
                    values.iter().map(|v| half::f16::from_f32(*v)).collect();
                Self {
                    dtype: Dtype::F16,
                    shape,
                    bytes: halves.iter().flat_map(|h| h.to_le_bytes()).collect(),
                    values: halves.iter().map(|h| h.to_f32()).collect(),
                }
            }
            WeightDtype::I8 => {
                return Err(ExportError::Unsupported(
                    "INT8 storage is Whisper's W8A8 encoder; an encoder exports f16 or f32".into(),
                ));
            }
        })
    }
}

impl View for &Stored {
    fn dtype(&self) -> Dtype {
        self.dtype
    }

    fn shape(&self) -> &[usize] {
        &self.shape
    }

    fn data(&self) -> Cow<'_, [u8]> {
        Cow::Borrowed(&self.bytes)
    }

    fn data_len(&self) -> usize {
        self.bytes.len()
    }
}

/// An exported model held in memory: its manifest and every tensor as stored.
#[derive(Debug, Clone)]
pub struct Exported {
    manifest: Manifest,
    tensors: BTreeMap<String, Stored>,
}

impl Exported {
    /// Writes `out_dir/weights.safetensors` and `out_dir/manifest.json`.
    ///
    /// # Errors
    ///
    /// [`ExportError::Io`] or [`ExportError::Write`] when a file cannot be written.
    pub fn write(&self, out_dir: &Path) -> Result<(), ExportError> {
        std::fs::create_dir_all(out_dir).map_err(|source| ExportError::Io {
            path: out_dir.to_path_buf(),
            source,
        })?;
        let metadata =
            std::collections::HashMap::from([("format".to_string(), MANIFEST_FORMAT.to_string())]);
        safetensors::serialize_to_file(
            self.tensors.iter().map(|(n, t)| (n.as_str(), t)),
            Some(metadata),
            &out_dir.join(WEIGHTS_FILE),
        )?;
        let manifest_path = out_dir.join(MANIFEST_FILE);
        let mut json =
            serde_json::to_string_pretty(&self.manifest).map_err(|source| ExportError::Json {
                path: manifest_path.clone(),
                source,
            })?;
        json.push('\n');
        std::fs::write(&manifest_path, json).map_err(|source| ExportError::Io {
            path: manifest_path,
            source,
        })
    }
}

impl TensorSource for Exported {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn tensor_f32(&self, name: &str) -> Result<Vec<f32>, WeightsError> {
        self.tensors
            .get(name)
            .map(|t| t.values.clone())
            .ok_or_else(|| WeightsError::Mismatch(format!("`{name}` is not in the export")))
    }
}

/// The manifest [`export_encoder`] would write for the snapshot in `model_dir`, with no tensors:
/// family, dimensions, head and row (or clip) limit, from the JSON files alone. A caller that
/// must know a model's size before it loads it (the engine's VRAM leases, its tokenizer's
/// `max_length`) reads this instead of converting the weights.
///
/// # Errors
///
/// [`ExportError`] naming the file that failed.
pub fn describe_encoder(
    model_dir: &Path,
    options: &ExportOptions,
) -> Result<Manifest, ExportError> {
    let (identity, max_seq_length) = if is_wav2vec2(model_dir)? {
        audio_identity(wav2vec2::describe(model_dir)?)
    } else {
        let (identity, max_seq_length, _) = describe_text(model_dir)?;
        (identity, max_seq_length)
    };
    Ok(finish(
        identity,
        max_seq_length,
        provenance(model_dir, options)?,
        options,
        Vec::new(),
    )?
    .manifest)
}

/// A wav2vec2 snapshot's identity and clip limit.
fn audio_identity(d: wav2vec2::Described) -> (Identity, usize) {
    (
        Identity {
            family: Family::Wav2vec2,
            dims: d.dims,
            head: d.head,
            audio: Some(d.audio),
            relative: None,
        },
        d.max_seq_length,
    )
}

/// Whether `model_dir` is a GLiNER snapshot: `gliner_config.json` and no `config.json`.
fn is_gliner(model_dir: &Path) -> bool {
    !model_dir.join("config.json").is_file() && model_dir.join("gliner_config.json").is_file()
}

/// Whether `model_dir` is a wav2vec2 snapshot: its `config.json` names the `wav2vec2` model type.
fn is_wav2vec2(model_dir: &Path) -> Result<bool, ExportError> {
    #[derive(serde::Deserialize)]
    struct ModelType {
        #[serde(default)]
        model_type: String,
    }
    if is_gliner(model_dir) {
        return Ok(false);
    }
    let kind: ModelType = read_json(&model_dir.join("config.json"))?;
    Ok(Family::from_model_type(&kind.model_type) == Some(Family::Wav2vec2))
}

/// A GLiNER snapshot's identity and row limit, from `gliner_config.json`.
fn describe_gliner(model_dir: &Path) -> Result<(Identity, usize), ExportError> {
    let gliner: hf::GlinerConfig = read_json(&model_dir.join("gliner_config.json"))?;
    let config = &gliner.encoder_config;
    let family = config.family()?;
    let dims = config.dims(family)?;
    let identity = Identity {
        family,
        dims,
        head: gliner::head(&gliner, dims.hidden_size)?,
        audio: None,
        relative: config.relative(family)?,
    };
    Ok((identity, gliner::MAX_TOKENS))
}

/// A BERT-family snapshot's identity, row limit and `Dense` module folders, from its JSON files
/// (a GLiNER snapshot's from `gliner_config.json`).
fn describe_text(model_dir: &Path) -> Result<(Identity, usize, Vec<PathBuf>), ExportError> {
    if is_gliner(model_dir) {
        let (identity, max_seq_length) = describe_gliner(model_dir)?;
        return Ok((identity, max_seq_length, Vec::new()));
    }
    let config: hf::HfConfig = read_json(&model_dir.join("config.json"))?;
    let family = config.family()?;
    if family.is_audio() {
        return Err(ExportError::Unsupported(
            "wav2vec2 is not a text snapshot".into(),
        ));
    }
    let dims = config.dims(family)?;
    let relative = config.relative(family)?;
    let (head, dense_dirs) = match hf::sentence_transformers_head(model_dir)? {
        Some(st) => (st.head, st.dense_dirs),
        None => (config.classifier(family)?, Vec::new()),
    };
    let limit = dims.max_tokens(family);
    let max_seq_length = hf::st_max_seq_length(model_dir)?.map_or(limit, |m| m.min(limit));
    let identity = Identity {
        family,
        dims,
        head,
        audio: None,
        relative,
    };
    Ok((identity, max_seq_length, dense_dirs))
}

/// Exports the snapshot in `model_dir` and returns the model in memory.
///
/// # Errors
///
/// [`ExportError`] naming the file or tensor that failed.
pub fn export_encoder(model_dir: &Path, options: &ExportOptions) -> Result<Exported, ExportError> {
    if is_gliner(model_dir) {
        return export_gliner(model_dir, options);
    }
    if is_wav2vec2(model_dir)? {
        let w = wav2vec2::export(model_dir)?;
        let source = provenance(model_dir, options)?;
        let (identity, max_seq_length) = audio_identity(w.described);
        return finish(identity, max_seq_length, source, options, w.tensors);
    }
    let (identity, max_seq_length, dense_dirs) = describe_text(model_dir)?;
    let source = provenance(model_dir, options)?;
    let family = identity.family;
    let weights = hf::open_weights(model_dir, &[hf::base_prefix(family), ""])?;
    let converted = convert::convert(
        (
            family,
            &identity.dims,
            &identity.head,
            identity.relative.as_ref(),
        ),
        &weights,
        &dense_dirs,
    )?;
    finish(identity, max_seq_length, source, options, converted)
}

/// A GLiNER snapshot (`gliner_config.json` and no `config.json`): the backbone's configuration
/// from `encoder_config`, its weights under [`gliner::GLINER_BACKBONE`], and the span head
/// ([`Head::Span`], [`gliner`]).
fn export_gliner(model_dir: &Path, options: &ExportOptions) -> Result<Exported, ExportError> {
    let (identity, max_seq_length) = describe_gliner(model_dir)?;
    let source = provenance(model_dir, options)?;
    let weights = hf::open_weights(model_dir, &[gliner::GLINER_BACKBONE])?;
    let converted = convert::convert(
        (
            identity.family,
            &identity.dims,
            &identity.head,
            identity.relative.as_ref(),
        ),
        &weights,
        &[],
    )?;
    finish(identity, max_seq_length, source, options, converted)
}

/// The model's identity and dimensions, as the manifest records them.
struct Identity {
    family: Family,
    dims: Dims,
    head: Head,
    audio: Option<AudioDims>,
    relative: Option<Relative>,
}

/// Rounds every converted tensor to the requested type and writes the manifest around them.
fn finish(
    Identity {
        family,
        dims,
        head,
        audio,
        relative,
    }: Identity,
    max_seq_length: usize,
    source: ot_whisper::manifest::Source,
    options: &ExportOptions,
    converted: Vec<convert::Tensor>,
) -> Result<Exported, ExportError> {
    let mut tensors = BTreeMap::new();
    let mut entries = BTreeMap::new();
    for (name, shape, values) in converted {
        let stored = Stored::new(options.dtype, shape, &values)?;
        entries.insert(
            name.clone(),
            TensorEntry {
                shape: stored.shape.clone(),
                sha256: hex(&Sha256::digest(&stored.bytes)),
            },
        );
        tensors.insert(name, stored);
    }
    let manifest = Manifest {
        format: MANIFEST_FORMAT.into(),
        family,
        dims,
        head,
        max_seq_length,
        audio,
        relative,
        source,
        dtype: options.dtype,
        tensors: entries,
    };
    manifest.validate()?;
    Ok(Exported { manifest, tensors })
}
