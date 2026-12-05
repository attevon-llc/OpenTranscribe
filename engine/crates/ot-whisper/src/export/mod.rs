//! Export a Hugging Face Whisper snapshot to the runtime's layout and manifest (plan section 5.6).
//!
//! [`export_whisper`] is the one exporter: `ot-whisper-bench export-whisper` calls it, and LN-D
//! calls it at provisioning. It reads `config.json`, `generation_config.json`, `tokenizer.json`
//! and the safetensors weights (one file or an index of shards), applies the layout of
//! [`crate::layout`], rounds to the requested type (`half::f16::from_f32`, round to nearest
//! even), and writes `weights.safetensors` and `manifest.json` with a sha256 per tensor.

mod convert;
mod hf;

use std::borrow::Cow;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use safetensors::{Dtype, View};
use sha2::{Digest, Sha256};
use thiserror::Error;

pub use hf::snapshot_source;

use crate::manifest::{
    MANIFEST_FILE, MANIFEST_FORMAT, Manifest, ManifestError, MelSpec, Source, TensorEntry,
    WEIGHTS_FILE, WeightDtype,
};
use crate::st::StError;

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
    /// The snapshot is not a Whisper this runtime can run.
    #[error("unsupported checkpoint: {0}")]
    Unsupported(String),
    /// The snapshot is inconsistent.
    #[error("invalid checkpoint: {0}")]
    Invalid(String),
    /// The manifest the export would write is invalid.
    #[error(transparent)]
    Manifest(#[from] ManifestError),
}

/// What [`export_whisper`] needs besides the snapshot.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExportOptions {
    /// Storage type of the exported weights.
    pub dtype: WeightDtype,
    /// Hub repository; inferred from a Hub cache path when `None`.
    pub repository: Option<String>,
    /// Hub revision; inferred from a Hub cache path when `None`.
    pub revision: Option<String>,
    /// SPDX licence id of the weights (the catalog is licence-aware, plan D4).
    pub license: String,
}

/// Exports the snapshot in `model_dir` to `out_dir` and returns the manifest it wrote.
///
/// # Errors
///
/// [`ExportError`] naming the file or tensor that failed. Nothing is written unless every
/// tensor converted.
pub fn export_whisper(
    model_dir: &Path,
    out_dir: &Path,
    options: &ExportOptions,
) -> Result<Manifest, ExportError> {
    let config: hf::HfConfig = hf::read_json(&model_dir.join("config.json"))?;
    let generation: hf::HfGeneration = hf::read_json(&model_dir.join("generation_config.json"))?;
    let dims = config.dims()?;
    if generation.alignment_heads.is_empty() {
        return Err(ExportError::Invalid(
            "generation_config.json lists no alignment_heads".into(),
        ));
    }
    let source = source(model_dir, options)?;
    let weights = hf::HfWeights::open(model_dir)?;
    let tensors = convert::convert(&dims, &weights)?;

    let mut stored = Vec::with_capacity(tensors.len());
    let mut entries = BTreeMap::new();
    for (name, shape, values) in tensors {
        let tensor = Stored::new(options.dtype, shape, &values);
        let sha256 = hex(&Sha256::digest(&tensor.bytes));
        entries.insert(
            name.clone(),
            TensorEntry {
                shape: tensor.shape.clone(),
                sha256,
            },
        );
        stored.push((name, tensor));
    }
    let manifest = Manifest {
        format: MANIFEST_FORMAT.into(),
        dims,
        alignment_heads: generation.alignment_heads.clone(),
        tokens: hf::token_ids(model_dir, &generation)?,
        languages: hf::languages(&generation),
        suppress_tokens: generation.suppress_tokens.clone(),
        begin_suppress_tokens: generation.begin_suppress_tokens.clone(),
        mel: MelSpec {
            n_mels: dims.num_mel_bins,
            n_fft: 400,
            hop_length: 160,
            sampling_rate: 16_000,
            n_frames: dims.input_frames(),
        },
        source,
        dtype: options.dtype,
        tensors: entries,
    };
    manifest.validate()?;

    std::fs::create_dir_all(out_dir).map_err(|source| ExportError::Io {
        path: out_dir.to_path_buf(),
        source,
    })?;
    let metadata = BTreeMap::from([("format".to_string(), MANIFEST_FORMAT.to_string())]);
    safetensors::serialize_to_file(
        stored,
        Some(metadata.into_iter().collect()),
        &out_dir.join(WEIGHTS_FILE),
    )?;
    let mut json = serde_json::to_string_pretty(&manifest).map_err(|source| ExportError::Json {
        path: out_dir.join(MANIFEST_FILE),
        source,
    })?;
    json.push('\n');
    let manifest_path = out_dir.join(MANIFEST_FILE);
    std::fs::write(&manifest_path, json).map_err(|source| ExportError::Io {
        path: manifest_path,
        source,
    })?;
    Ok(manifest)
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

/// Lower-case hex of a digest.
#[must_use]
pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// One converted tensor, as it is written.
struct Stored {
    dtype: Dtype,
    shape: Vec<usize>,
    bytes: Vec<u8>,
}

impl Stored {
    fn new(dtype: WeightDtype, shape: Vec<usize>, values: &[f32]) -> Self {
        let (dtype, bytes) = match dtype {
            WeightDtype::F32 => (
                Dtype::F32,
                values.iter().flat_map(|v| v.to_le_bytes()).collect(),
            ),
            WeightDtype::F16 => (
                Dtype::F16,
                values
                    .iter()
                    .flat_map(|v| half::f16::from_f32(*v).to_le_bytes())
                    .collect(),
            ),
        };
        Self {
            dtype,
            shape,
            bytes,
        }
    }
}

impl View for Stored {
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
