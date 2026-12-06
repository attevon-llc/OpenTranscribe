//! What every Hugging Face snapshot exporter shares: where the weights came from.
//!
//! Public so the other native runtimes of the workspace (`ot-encoder`) export through the same
//! code as Whisper instead of a copy. [`SnapshotError`] is the one error of these helpers; each
//! exporter maps it into its own error type with a `From` impl, so a message reads the same
//! whichever runtime raised it.

use std::path::Path;

use thiserror::Error;

use super::ExportOptions;
use crate::manifest::Source;

/// A snapshot helper that failed, with what failed.
#[derive(Debug, Error)]
pub enum SnapshotError {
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
