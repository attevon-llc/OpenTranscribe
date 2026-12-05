//! The speaker-embedding model on its own, with the v4 tiling rule (compiled only with a CUDA
//! feature). Docs: <https://docs.rs/speakrs/0.8.1> (`EmbeddingModel::embed`, `ModelBundle`).

use std::path::Path;

use serde::Serialize;
use speakrs::inference::EmbeddingModel;
use speakrs::{ModelBundle, RuntimeConfig};
use spike_common::{Result, SpikeError};

use crate::cli::{MathArg, ModeArg};
use crate::engine::{cuda_math, execution_mode};

/// Resolve the model bundle: a local directory, or the pinned download.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] when the directory lacks the model files or the download fails.
pub fn model_bundle(models_dir: Option<&Path>, mode: ModeArg) -> Result<ModelBundle> {
    match models_dir {
        Some(dir) => ModelBundle::from_dir(dir),
        None => ModelBundle::from_pretrained(execution_mode(mode)),
    }
    .map_err(|e| SpikeError::engine("speakrs model bundle", e))
}

/// Load the speaker-embedding model alone, on the target card.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] when the CUDA backend cannot start or the weights are missing.
pub fn embedding_model(
    bundle: &ModelBundle,
    mode: ModeArg,
    math: MathArg,
) -> Result<EmbeddingModel> {
    let runtime = RuntimeConfig::default().with_cuda_embedding_math(cuda_math(math));
    EmbeddingModel::with_mode_and_config(bundle.embedding_path(), execution_mode(mode), &runtime)
        .map_err(|e| SpikeError::engine("speakrs embedding model", e))
}

/// One embedding of `audio` of any length with a uniform mask. speakrs pads or truncates the
/// input to the model's 10 s window itself.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] on an inference failure.
pub fn embed_native(model: &mut EmbeddingModel, audio: &[f32]) -> Result<Vec<f32>> {
    model
        .embed(audio)
        .map(|v| v.to_vec())
        .map_err(|e| SpikeError::engine("embed", e))
}

/// The v4 rule: tile `audio` to 10 s windows ([`crate::tile::fit_to_window`]), embed each, pool.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] on an inference failure, or [`SpikeError::Invalid`] when the
/// clip is empty or its embeddings cancel out.
pub fn embed_tiled(model: &mut EmbeddingModel, audio: &[f32]) -> Result<Vec<f32>> {
    let vectors = crate::tile::fit_to_window(audio)
        .iter()
        .map(|tile| embed_native(model, tile))
        .collect::<Result<Vec<_>>>()?;
    crate::tile::pool(&vectors)
        .ok_or_else(|| SpikeError::Invalid("no usable embedding for the clip".into()))
}

/// Name, size and SHA-256 of a model file: the checkpoint identity recorded with every result.
#[derive(Debug, Serialize)]
pub struct FileIdentity {
    /// File name inside the model directory.
    pub name: String,
    /// Size in bytes.
    pub bytes: u64,
    /// Lowercase hex SHA-256.
    pub sha256: String,
}

/// Hash every regular file directly inside the bundle's model directory.
///
/// # Errors
///
/// Returns [`SpikeError::Io`] when the directory or a file cannot be read.
pub fn checkpoint_identity(bundle: &ModelBundle) -> Result<Vec<FileIdentity>> {
    use sha2::{Digest, Sha256};
    let dir = bundle.plda_dir();
    let io = |op, path: &Path| {
        let path = path.to_path_buf();
        move |source| SpikeError::Io { op, path, source }
    };
    let mut identities = Vec::new();
    for entry in std::fs::read_dir(dir).map_err(io("read dir", dir))? {
        let path = entry.map_err(io("read dir", dir))?.path();
        if !path.is_file() {
            continue;
        }
        let mut file = std::fs::File::open(&path).map_err(io("read", &path))?;
        let mut hasher = Sha256::new();
        let bytes = std::io::copy(&mut file, &mut hasher).map_err(io("read", &path))?;
        identities.push(FileIdentity {
            name: path
                .file_name()
                .map_or_else(String::new, |n| n.to_string_lossy().into_owned()),
            bytes,
            sha256: format!("{:x}", hasher.finalize()),
        });
    }
    identities.sort_by(|a, b| a.name.cmp(&b.name));
    Ok(identities)
}
