//! What every Hugging Face snapshot exporter shares: reading its JSON files, reading its
//! safetensors weights (one file or the shards of `model.safetensors.index.json`, the weight map
//! the Hub writes for sharded checkpoints) and recording where they came from.
//!
//! Public so the other native runtimes of the workspace (`ot-encoder`) export through the same
//! code as Whisper instead of a copy. [`SnapshotError`] is the one error of these helpers; each
//! exporter maps it into its own error type with a `From` impl, so a message reads the same
//! whichever runtime raised it.

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde::de::DeserializeOwned;
use thiserror::Error;

use super::ExportOptions;
use crate::manifest::Source;
use crate::st::{MappedSafetensors, StError};

/// A snapshot helper that failed, with what failed.
#[derive(Debug, Error)]
pub enum SnapshotError {
    /// A file could not be read.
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
    File(#[from] StError),
    /// The checkpoint has no tensor of this (full) name.
    #[error("checkpoint has no tensor `{0}`")]
    MissingTensor(String),
    /// Provenance (`"repository"` or `"revision"`) was neither given nor in a Hub cache path.
    #[error("{0} is not in the path (not a Hub cache snapshot); pass it explicitly")]
    Provenance(&'static str),
}

/// `(repository, revision)` from a Hub cache path `.../models--org--name/snapshots/<revision>`.
#[must_use]
pub fn snapshot_source(dir: &Path) -> Option<(String, String)> {
    let revision = dir.file_name()?.to_str()?.to_string();
    let snapshots = dir.parent()?;
    if snapshots.file_name()? != "snapshots" {
        return None;
    }
    let repo_dir = snapshots.parent()?.file_name()?.to_str()?;
    let repository = repo_dir.strip_prefix("models--")?.replacen("--", "/", 1);
    Some((repository, revision))
}

/// The manifest's provenance: repository and revision as given in `options`, else read from a
/// Hub cache path ([`snapshot_source`]), and the licence from `options`.
///
/// # Errors
///
/// [`SnapshotError::Provenance`] naming the field that is neither given nor in the path.
pub fn provenance(model_dir: &Path, options: &ExportOptions) -> Result<Source, SnapshotError> {
    let inferred = snapshot_source(model_dir);
    let pick = |given: &Option<String>, from_path: Option<String>, what: &'static str| {
        given
            .clone()
            .or(from_path)
            .ok_or(SnapshotError::Provenance(what))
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

/// Reads and parses one JSON file of a snapshot.
///
/// # Errors
///
/// [`SnapshotError::Io`] or [`SnapshotError::Json`] naming the file.
pub fn read_json<T: DeserializeOwned>(path: &Path) -> Result<T, SnapshotError> {
    let text = std::fs::read_to_string(path).map_err(|source| SnapshotError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    serde_json::from_str(&text).map_err(|source| SnapshotError::Json {
        path: path.to_path_buf(),
        source,
    })
}

/// A snapshot's weights: one file, or the shards of `model.safetensors.index.json`, with the
/// base model's tensor prefix found once.
#[derive(Debug)]
pub struct HfWeights {
    files: Vec<MappedSafetensors>,
    owner: HashMap<String, usize>,
    prefix: String,
}

#[derive(Debug, Deserialize)]
struct WeightIndex {
    weight_map: BTreeMap<String, String>,
}

impl HfWeights {
    /// Maps the weights of `dir` and picks the first of `prefixes` under which `probe` exists, or
    /// the last of them when none matches (a task checkpoint names its tensors `model.` or
    /// `bert.`, a bare model save names them without a prefix). Whisper passes
    /// `["model.", ""]` and `"encoder.conv1.weight"`.
    ///
    /// # Errors
    ///
    /// [`SnapshotError`] when the index or a weights file cannot be read.
    pub fn open(dir: &Path, prefixes: &[&str], probe: &str) -> Result<Self, SnapshotError> {
        let index_path = dir.join("model.safetensors.index.json");
        let (paths, owner_names): (Vec<PathBuf>, Vec<(String, String)>) = if index_path.is_file() {
            let index: WeightIndex = read_json(&index_path)?;
            let mut shards: Vec<String> = index.weight_map.values().cloned().collect();
            shards.sort();
            shards.dedup();
            (
                shards.iter().map(|s| dir.join(s)).collect(),
                index.weight_map.into_iter().collect(),
            )
        } else {
            (vec![dir.join("model.safetensors")], Vec::new())
        };
        let files = paths
            .iter()
            .map(|p| MappedSafetensors::open(p))
            .collect::<Result<Vec<_>, _>>()?;
        let mut owner = HashMap::new();
        if owner_names.is_empty() {
            if let Some(first) = files.first() {
                for name in first.tensors()?.names() {
                    owner.insert(name.to_string(), 0);
                }
            }
        } else {
            for (name, shard) in owner_names {
                let at = paths.iter().position(|p| p.ends_with(&shard)).unwrap_or(0);
                owner.insert(name, at);
            }
        }
        let prefix = prefixes
            .iter()
            .find(|p| owner.contains_key(&format!("{p}{probe}")))
            .or(prefixes.last())
            .map_or_else(String::new, |p| (*p).to_string());
        Ok(Self {
            files,
            owner,
            prefix,
        })
    }

    /// The prefix the base model's tensors carry (`""` for a bare model save).
    #[must_use]
    pub fn prefix(&self) -> &str {
        &self.prefix
    }

    /// A base-model tensor by its name under [`Self::prefix`], as `f32`.
    ///
    /// # Errors
    ///
    /// [`SnapshotError::MissingTensor`] or [`SnapshotError::File`].
    pub fn f32(&self, name: &str) -> Result<(Vec<usize>, Vec<f32>), SnapshotError> {
        self.f32_full(&format!("{}{name}", self.prefix))
    }

    /// A tensor by its full name (a task head outside the base model's prefix), as `f32`.
    ///
    /// # Errors
    ///
    /// [`SnapshotError::MissingTensor`] or [`SnapshotError::File`].
    pub fn f32_full(&self, full: &str) -> Result<(Vec<usize>, Vec<f32>), SnapshotError> {
        let file = self
            .owner
            .get(full)
            .and_then(|i| self.files.get(*i))
            .ok_or_else(|| SnapshotError::MissingTensor(full.to_string()))?;
        Ok(file.f32(full)?)
    }
}
