//! Export a Hugging Face BERT-family snapshot to the runtime's layout and manifest.
//!
//! [`export_encoder`] is the one exporter: `ot-encoder-bench export` calls it, and the engine's
//! provisioning (FD-4) will. It reads `config.json`, the safetensors weights (one file or an
//! index of shards) and, for a sentence-transformers model, `modules.json` and its module
//! folders; applies [`crate::layout`]; rounds to the requested type (`half::f16::from_f32`,
//! round to nearest even); and returns an [`Exported`] model that is written with
//! [`Exported::write`] or used in memory through [`TensorSource`]. Pickle-only checkpoints are
//! refused with the conversion to run first (FD-4).
//!
//! It is `ot_whisper::export`'s pattern for this crate's layout; the option, provenance and hash
//! helpers are `ot-whisper`'s.

mod convert;
mod hf;

use std::borrow::Cow;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

pub use ot_whisper::export::ExportOptions;
use ot_whisper::export::{hex, snapshot_source};
use ot_whisper::manifest::{Source, TensorEntry, WeightDtype};
use ot_whisper::st::StError;
use safetensors::{Dtype, View};
use sha2::{Digest, Sha256};
use thiserror::Error;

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

/// One stored tensor: its little-endian bytes and the `f32` values they hold.
#[derive(Debug, Clone)]
struct Stored {
    dtype: Dtype,
    shape: Vec<usize>,
    bytes: Vec<u8>,
    values: Vec<f32>,
}

impl Stored {
    fn new(dtype: WeightDtype, shape: Vec<usize>, values: &[f32]) -> Self {
        match dtype {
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
        }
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

/// Exports the snapshot in `model_dir` and returns the model in memory.
///
/// # Errors
///
/// [`ExportError`] naming the file or tensor that failed.
pub fn export_encoder(model_dir: &Path, options: &ExportOptions) -> Result<Exported, ExportError> {
    let config: hf::HfConfig = hf::read_json(&model_dir.join("config.json"))?;
    let family = config.family()?;
    let dims = config.dims(family)?;
    let st = hf::sentence_transformers_head(model_dir)?;
    let (head, dense_dirs) = match st {
        Some(st) => (st.head, st.dense_dirs),
        None => (config.classifier(family)?, Vec::new()),
    };
    let limit = dims.max_tokens(family);
    let max_seq_length = hf::st_max_seq_length(model_dir)?.map_or(limit, |m| m.min(limit));
    let source = source(model_dir, options)?;
    let weights = hf::HfWeights::open(model_dir, family)?;
    let converted = convert::convert(family, &dims, &head, &weights, &dense_dirs)?;

    let mut tensors = BTreeMap::new();
    let mut entries = BTreeMap::new();
    for (name, shape, values) in converted {
        let stored = Stored::new(options.dtype, shape, &values);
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
        source,
        dtype: options.dtype,
        tensors: entries,
    };
    manifest.validate()?;
    Ok(Exported { manifest, tensors })
}

fn source(model_dir: &Path, options: &ExportOptions) -> Result<Source, ExportError> {
    let inferred = snapshot_source(model_dir);
    let pick = |given: &Option<String>, from_path: Option<String>, what: &str| {
        given.clone().or(from_path).ok_or_else(|| {
            ExportError::Invalid(format!(
                "{what} is not in the path (not a Hub cache snapshot); pass it explicitly"
            ))
        })
    };
    Ok(Source {
        repository: pick(
            &options.repository,
            inferred.as_ref().map(|s| s.0.clone()),
            "repository",
        )?,
        revision: pick(&options.revision, inferred.map(|s| s.1), "revision")?,
        license: options.license.clone(),
    })
}
