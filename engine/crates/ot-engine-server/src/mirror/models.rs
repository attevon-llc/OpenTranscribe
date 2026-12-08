//! Weights from the mirror: the models root's own layout under `mirror.models_prefix`.

use std::path::Path;

use object_store::ObjectStore;

use super::{MirrorError, fetch, key};
use crate::models::acceptance;
use crate::models::manifest::Manifest;
use crate::models::provision::{self, State, file_matches};

/// What a sync did, set by set.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ModelsSync {
    /// Sets now complete here and verified (their missing files fetched from the mirror).
    pub copied: Vec<String>,
    /// Sets already verified here; the mirror was not read for them.
    pub present: Vec<String>,
    /// Sets the mirror does not hold (or holds only part of); left as they were.
    pub absent: Vec<String>,
    /// Sets complete on disk that `verify` refused (a licence not accepted here, say), with why;
    /// the serving check reports them as it would without a mirror.
    pub unverified: Vec<(String, String)>,
    /// Whether the licence acceptance log was copied (this host had none).
    pub acceptances_copied: bool,
}

/// Copies every locked set of `manifest` the mirror holds under `prefix` into `root`.
///
/// # Errors
///
/// [`MirrorError::Mismatch`] for an object that is not the size and sha256 the manifest pins (the
/// engine refuses to start on it), [`MirrorError::Store`] for a store that answers an error, or
/// a local I/O error.
pub async fn sync(
    store: &dyn ObjectStore,
    prefix: &str,
    root: &Path,
    manifest: &Manifest,
) -> Result<ModelsSync, MirrorError> {
    let mut out = ModelsSync::default();
    let log = acceptance::log_path(root);
    if !log.exists() {
        let rel = format!("{}/{}", acceptance::LOG_DIR, acceptance::LOG_FILE);
        out.acceptances_copied = fetch(store, &key(prefix, &rel), &log, |_, _| Ok(()))
            .await?
            .is_some();
    }
    for (name, set) in &manifest.sets {
        if !set.is_locked() {
            continue;
        }
        if provision::evaluate(root, manifest, name).state == State::Verified {
            out.present.push(name.clone());
            continue;
        }
        let dir = set.path_under(root);
        let mut complete = true;
        // The pulled files and the ones provisioning converts from them: the mirror is a copy
        // of a provisioned root, so it holds both, each pinned by the manifest.
        let pinned = set
            .files
            .iter()
            .map(|f| (&f.name, f.size, &f.sha256))
            .chain(set.converted.iter().map(|c| (&c.name, c.size, &c.sha256)));
        for (file_name, pinned_size, pinned_sha) in pinned {
            let dest = dir.join(file_name);
            if file_matches(&dest, pinned_size, pinned_sha) {
                continue;
            }
            let rel = format!("{}/{}/{file_name}", set.dir, set.revision);
            let accept = |size: u64, sha: &str| {
                if size == pinned_size && sha == pinned_sha.as_str() {
                    Ok(())
                } else {
                    Err(format!(
                        "is {size} bytes with sha256 {sha}; the manifest pins {pinned_size} \
                         bytes and {pinned_sha}"
                    ))
                }
            };
            if fetch(store, &key(prefix, &rel), &dest, accept)
                .await?
                .is_none()
            {
                complete = false;
                break;
            }
        }
        if !complete {
            out.absent.push(name.clone());
            continue;
        }
        let (root_owned, manifest_owned, set_name) =
            (root.to_path_buf(), manifest.clone(), name.clone());
        let verified = tokio::task::spawn_blocking(move || {
            provision::verify(&root_owned, &manifest_owned, &set_name)
        })
        .await
        .map_err(|e| MirrorError::Store(format!("verify task: {e}")))?;
        match verified {
            Ok(_) => out.copied.push(name.clone()),
            Err(e) => out.unverified.push((name.clone(), e.to_string())),
        }
    }
    Ok(out)
}
