//! Export a Hugging Face Whisper snapshot to the runtime's layout and manifest.
//!
//! [`export_whisper`] is the one exporter: `ot-whisper-bench export-whisper` calls it, and the engine
//! calls it at provisioning. It reads `config.json`, `generation_config.json`, the tokenizer
//! (`tokenizer.json`, or the slow tokenizer's files of a fine-tune that ships no
//! `tokenizer.json`: [`tokenizer`]) and the safetensors weights (one file or an index of
//! shards), applies the layout of [`crate::layout`], rounds to the requested type
//! (`half::f16::from_f32`, round to nearest even; an INT8 export quantizes
//! [`crate::layout::int8_products`] per row by [`crate::quant`] and stores each scale beside its
//! weight), and writes `weights.safetensors`, `manifest.json` with a sha256 per tensor, and
//! [`TOKENIZER_FILE`]. The same snapshot gives the same bytes.
//!
//! [`snapshot`] holds the parts every snapshot exporter of the workspace shares (`ot-encoder`
//! exports through them too).

mod convert;
mod hf;
pub mod snapshot;
pub mod tokenizer;

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use safetensors::{Dtype, View};
use sha2::{Digest, Sha256};
use thiserror::Error;

pub use snapshot::{SnapshotError, provenance, snapshot_source};
pub use tokenizer::TOKENIZER_FILE;

use crate::manifest::{
    MANIFEST_FILE, MANIFEST_FORMAT, Manifest, ManifestError, MelSpec, TensorEntry, WEIGHTS_FILE,
    WeightDtype,
};
use crate::st::StError;
use crate::{layout, quant};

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

/// What [`export_whisper`] needs besides the snapshot.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExportOptions {
    /// Storage type of the exported weights.
    pub dtype: WeightDtype,
    /// Hub repository; inferred from a Hub cache path when `None`.
    pub repository: Option<String>,
    /// Hub revision; inferred from a Hub cache path when `None`.
    pub revision: Option<String>,
    /// SPDX licence id of the weights (the catalog is licence-aware).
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
    export_whisper_with_progress(model_dir, out_dir, options, &mut |_, _| {})
}

/// [`export_whisper`], reporting `(steps done, steps in all)` to `progress` as it goes: one step
/// per tensor stored, and a last one when the files are written (`done == total` only then).
///
/// # Errors
///
/// As [`export_whisper`].
pub fn export_whisper_with_progress(
    model_dir: &Path,
    out_dir: &Path,
    options: &ExportOptions,
    progress: &mut dyn FnMut(usize, usize),
) -> Result<Manifest, ExportError> {
    let config: hf::HfConfig = snapshot::read_json(&model_dir.join("config.json"))?;
    let generation: hf::HfGeneration =
        snapshot::read_json(&model_dir.join("generation_config.json"))?;
    let dims = config.dims()?;
    let alignment_heads = hf::alignment_heads(&generation, &dims);
    let tokenizer = tokenizer::snapshot_tokenizer(model_dir)?;
    let source = provenance(model_dir, options)?;
    let weights = snapshot::HfWeights::open(model_dir, &["model.", ""], "encoder.conv1.weight")?;
    let tensors = convert::convert(&dims, &weights)?;
    let int8: BTreeSet<String> = match options.dtype {
        WeightDtype::I8 => layout::int8_products(&dims).into_iter().collect(),
        WeightDtype::F16 | WeightDtype::F32 => BTreeSet::new(),
    };

    let mut stored = Vec::with_capacity(tensors.len() + int8.len());
    let mut entries = BTreeMap::new();
    let mut keep = |name: String, tensor: Stored| {
        let sha256 = hex(&Sha256::digest(&tensor.bytes));
        entries.insert(
            name.clone(),
            TensorEntry {
                shape: tensor.shape.clone(),
                sha256,
            },
        );
        stored.push((name, tensor));
    };
    let steps = tensors.len() + 1;
    progress(0, steps);
    for (i, (name, shape, values)) in tensors.into_iter().enumerate() {
        progress(i, steps);
        if int8.contains(&name) {
            let (q, scales) = quant::quantize_rows(&values, shape[1]);
            keep(layout::qscale(&name), Stored::f32(vec![shape[0]], &scales));
            keep(name, Stored::i8(shape, &q));
        } else if options.dtype == WeightDtype::F32 {
            keep(name, Stored::f32(shape, &values));
        } else {
            keep(name, Stored::f16(shape, &values));
        }
    }
    let manifest = Manifest {
        format: MANIFEST_FORMAT.into(),
        dims,
        alignment_heads,
        word_timing: hf::word_timing(&generation),
        tokens: hf::token_ids(&tokenizer.added, &generation)?,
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
    let tokenizer_path = out_dir.join(TOKENIZER_FILE);
    std::fs::write(&tokenizer_path, &tokenizer.json).map_err(|source| ExportError::Io {
        path: tokenizer_path,
        source,
    })?;
    progress(steps, steps);
    Ok(manifest)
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
    fn f32(shape: Vec<usize>, values: &[f32]) -> Self {
        Self {
            dtype: Dtype::F32,
            shape,
            bytes: values.iter().flat_map(|v| v.to_le_bytes()).collect(),
        }
    }

    /// Rounded to nearest even.
    fn f16(shape: Vec<usize>, values: &[f32]) -> Self {
        Self {
            dtype: Dtype::F16,
            shape,
            bytes: values
                .iter()
                .flat_map(|v| half::f16::from_f32(*v).to_le_bytes())
                .collect(),
        }
    }

    fn i8(shape: Vec<usize>, values: &[i8]) -> Self {
        Self {
            dtype: Dtype::I8,
            shape,
            bytes: values.iter().flat_map(|v| v.to_le_bytes()).collect(),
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
