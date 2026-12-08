//! Removing an optional model set from the admin surface (`AdminService.UninstallModelSet`).
//!
//! Only a set a default install leaves out is removed (an `optional` set or one behind a licence),
//! never while an install or another removal runs. The [`super::Activate`] hooks withdraw the set's
//! model from the running engine first: the registry unloads it if it is idle on the card and
//! refuses while it loads or has work, and no new job finds it. A model the engine serves that no
//! hook withdraws (a live streaming model, whose slots are fixed at start) keeps its files. Then the
//! set's directory goes, and for a `<model>-native` set its exports, each only when it resolves
//! inside the models root, and the set's line in `engine-provision.json`. Licence acceptances stay:
//! they are the administrator's record, not the set's files.

use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use super::{Installer, NATIVE_SUFFIX, lock};
use crate::models::provision;

/// Why a set was not removed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum Kept {
    /// The manifest has no such set.
    #[error("no model set named `{0}` in the manifest")]
    UnknownSet(String),
    /// A default install provisions the set.
    #[error("model set `{0}` is part of a default install; only an optional set is removed")]
    Required(String),
    /// An install or another removal is running.
    #[error("{0}")]
    Busy(String),
    /// The running engine serves the set's model and cannot stop now.
    #[error("{0}")]
    InUse(String),
    /// Removing a file failed.
    #[error("removing model set `{set}`: {error}")]
    Io {
        /// The set.
        set: String,
        /// What failed.
        error: String,
    },
}

/// Clears the removal flag however the removal ends.
struct Removing<'a>(&'a AtomicBool);

impl Drop for Removing<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

impl Installer {
    /// Removes the optional set `set` from the models root, withdrawing its model from the
    /// running engine first. `served` is what the engine serves now (`Shared::loaded_models`).
    /// Returns whether anything of the set was on disk.
    ///
    /// # Errors
    ///
    /// [`Kept`]: an unknown or default set, an install or removal running, a model the engine
    /// cannot stop serving now, or an I/O error.
    pub async fn uninstall(self: &Arc<Self>, set: &str, served: &[String]) -> Result<bool, Kept> {
        let pinned = self
            .manifest
            .set(set)
            .map_err(|_| Kept::UnknownSet(set.to_owned()))?;
        if !(pinned.optional || pinned.acceptance.is_some()) {
            return Err(Kept::Required(set.to_owned()));
        }
        {
            let jobs = self.jobs();
            if let Some((name, _)) = jobs.iter().find(|(_, j)| !j.phase().ended()) {
                return Err(Kept::Busy(format!(
                    "model set `{name}` is installing; remove `{set}` once it is done"
                )));
            }
            if self.removing.swap(true, Ordering::AcqRel) {
                return Err(Kept::Busy("another model set is being removed".to_owned()));
            }
        }
        let this = Arc::clone(self);
        let (name, model) = (set.to_owned(), model_of(set).to_owned());
        let serves = served.contains(&model);
        tokio::task::spawn_blocking(move || {
            let _removing = Removing(&this.removing);
            this.remove_now(&name, &model, serves)
        })
        .await
        .map_err(|e| Kept::Io {
            set: set.to_owned(),
            error: e.to_string(),
        })?
    }

    fn remove_now(&self, set: &str, model: &str, serves: bool) -> Result<bool, Kept> {
        match self.withdraw(set)? {
            Some(id) => {
                tracing::info!(%set, model = %id, "a removed model set is no longer served");
                lock(&self.activated).remove(&id);
                lock(&self.withdrawn).insert(id);
            }
            None if serves && !lock(&self.withdrawn).contains(model) => {
                return Err(Kept::InUse(format!(
                    "the running engine serves `{model}` from model set `{set}` and cannot stop \
                     serving it while it runs (a live streaming model's slots are fixed when the \
                     engine starts)"
                )));
            }
            None => {}
        }
        let io = |error: std::io::Error| Kept::Io {
            set: set.to_owned(),
            error: error.to_string(),
        };
        let pinned = self
            .manifest
            .set(set)
            .map_err(|_| Kept::UnknownSet(set.to_owned()))?;
        let mut removed = false;
        for dir in self.dirs_of(set, model, &pinned.path_under(&self.root), &pinned.revision) {
            removed |= remove_under(&self.root, &dir).map_err(io)?;
        }
        provision::forget(&self.root, set).map_err(|e| Kept::Io {
            set: set.to_owned(),
            error: e.to_string(),
        })?;
        self.jobs().remove(set);
        tracing::info!(%set, removed, "a model set was removed");
        Ok(removed)
    }

    /// The first hook that withdraws the set's model, or the reason one refused.
    fn withdraw(&self, set: &str) -> Result<Option<String>, Kept> {
        for hook in &self.activators {
            match hook.deactivate(set) {
                Ok(Some(model)) => return Ok(Some(model)),
                Ok(None) => {}
                Err(reason) => return Err(Kept::InUse(reason)),
            }
        }
        Ok(None)
    }

    /// The set's directory, and for a `<model>-native` set the exports made from it.
    fn dirs_of(&self, set: &str, model: &str, dir: &Path, revision: &str) -> Vec<PathBuf> {
        let mut dirs = vec![dir.to_path_buf()];
        if set.ends_with(NATIVE_SUFFIX) {
            dirs.extend(exports(&self.root, model, revision));
        }
        dirs
    }
}

/// Where the exports of `model` at `revision` live (FP16, and INT8 beside it).
#[cfg(feature = "whisper-cpu")]
fn exports(root: &Path, model: &str, revision: &str) -> Vec<PathBuf> {
    use ot_whisper::manifest::WeightDtype;
    [WeightDtype::F16, WeightDtype::I8]
        .into_iter()
        .map(|dtype| crate::models::export::native_dir(root, model, revision, dtype))
        .collect()
}

/// A build without the exporter writes no exports.
#[cfg(not(feature = "whisper-cpu"))]
fn exports(_root: &Path, _model: &str, _revision: &str) -> Vec<PathBuf> {
    Vec::new()
}

/// The model a set holds: a `<model>-native` set holds `<model>`.
fn model_of(set: &str) -> &str {
    set.strip_suffix(NATIVE_SUFFIX).unwrap_or(set)
}

/// Removes `dir` (a symlink is removed, never followed) when it lies inside `root`, then its
/// parent if that is left empty. False when there was nothing to remove.
///
/// # Errors
///
/// `dir` resolves outside `root`, or an I/O error.
fn remove_under(root: &Path, dir: &Path) -> std::io::Result<bool> {
    let meta = match std::fs::symlink_metadata(dir) {
        Ok(meta) => meta,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e),
    };
    let root = root.canonicalize()?;
    let parent = dir
        .parent()
        .ok_or_else(|| std::io::Error::other(format!("{} has no parent", dir.display())))?
        .canonicalize()?;
    if parent == root || !parent.starts_with(&root) {
        return Err(std::io::Error::other(format!(
            "{} is not inside the models root {}",
            dir.display(),
            root.display()
        )));
    }
    if meta.is_dir() {
        std::fs::remove_dir_all(dir)?;
    } else {
        std::fs::remove_file(dir)?;
    }
    if std::fs::read_dir(&parent)?.next().is_none() {
        std::fs::remove_dir(&parent)?;
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::remove_under;

    #[test]
    fn a_directory_outside_the_models_root_is_never_removed() -> std::io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let (root, outside) = (tmp.path().join("models"), tmp.path().join("other/rev"));
        std::fs::create_dir_all(root.join("set/rev"))?;
        std::fs::create_dir_all(&outside)?;
        let escaping = root.join("../other/rev");

        assert!(remove_under(&root, &escaping).is_err());
        assert!(outside.exists());
        assert!(
            remove_under(&root, &root.join("set")).is_err(),
            "the root's own children are sets, not revisions"
        );
        assert!(remove_under(&root, &root.join("set/rev"))?);
        assert!(
            !root.join("set").exists(),
            "an emptied set directory goes too"
        );
        assert!(root.exists());
        assert!(!remove_under(&root, &root.join("set/rev"))?);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn a_symlinked_revision_is_unlinked_not_followed() -> std::io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let (root, target) = (tmp.path().join("models"), tmp.path().join("elsewhere"));
        std::fs::create_dir_all(root.join("set"))?;
        std::fs::create_dir_all(&target)?;
        std::fs::write(target.join("weights.bin"), b"keep")?;
        std::os::unix::fs::symlink(&target, root.join("set/rev"))?;

        assert!(remove_under(&root, &root.join("set/rev"))?);
        assert!(target.join("weights.bin").exists());
        Ok(())
    }
}
