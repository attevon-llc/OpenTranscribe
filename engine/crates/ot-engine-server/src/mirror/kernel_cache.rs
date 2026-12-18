//! The CUDA JIT cache from and to the mirror.
//!
//! Layout under `<mirror.kernel_cache_prefix>/<driver version>/<kernel family>/`: `files/<path>`
//! for each file of the cache directory, and `index.json` listing every path with its size and
//! sha256. The index is written after every file and read before any, so a reader either finds a
//! complete cache or none. The driver version is in the key because a new driver invalidates the
//! cache; the family because two builds of the engine embed different kernels.

use std::path::{Component, Path, PathBuf};

use object_store::path::Path as ObjectPath;
use object_store::{ObjectStore, ObjectStoreExt as _, PutPayload};
use serde::{Deserialize, Serialize};

use super::{MirrorError, fetch, key};
use sha2::{Digest, Sha256};

use crate::models::hex;
use crate::models::provision::file_matches;

/// `schema` of the index.
pub(crate) const INDEX_SCHEMA: u32 = 1;
/// Name of the index under a cache's key.
pub(crate) const INDEX: &str = "index.json";
/// Files one cache may hold; a bound on what a start downloads and an upload walks.
pub(crate) const MAX_FILES: usize = 65_536;

/// The index of one mirrored cache.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Index {
    /// [`INDEX_SCHEMA`].
    pub schema: u32,
    /// Every file, by path relative to the cache directory (`/`-separated).
    pub files: Vec<IndexEntry>,
}

/// One file of a mirrored cache.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct IndexEntry {
    /// Path under the cache directory.
    pub path: String,
    /// Bytes.
    pub size: u64,
    /// Lower-case hex sha256.
    pub sha256: String,
}

/// The key of the cache for `driver` and `family` under `prefix`.
#[must_use]
pub fn cache_key(prefix: &str, driver: &str, family: &str) -> String {
    key(prefix, &format!("{driver}/{family}"))
}

/// What a restore found.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Restored {
    /// The mirror holds no cache for this key: the start compiles its kernels (a cold JIT).
    Absent,
    /// The cache was restored; this many files were fetched (the rest were already here).
    Fetched(usize),
}

/// A path of the index as a path under `dir`, or `None` when it would leave `dir`.
fn local_path(dir: &Path, rel: &str) -> Option<PathBuf> {
    let rel = Path::new(rel);
    let inside =
        !rel.as_os_str().is_empty() && rel.components().all(|c| matches!(c, Component::Normal(_)));
    inside.then(|| dir.join(rel))
}

/// Restores the cache at `cache_key` into `dir`.
///
/// # Errors
///
/// [`MirrorError::Index`] for an index that does not parse, holds too many files or names a
/// path outside `dir`; [`MirrorError::Mismatch`] for a file that differs from the index;
/// [`MirrorError::Store`] or an I/O error.
pub async fn restore(
    store: &dyn ObjectStore,
    cache_key: &str,
    dir: &Path,
) -> Result<Restored, MirrorError> {
    let index_key = format!("{cache_key}/{INDEX}");
    let index = match store.get(&ObjectPath::from(index_key.as_str())).await {
        Ok(r) => r
            .bytes()
            .await
            .map_err(|e| MirrorError::Store(format!("{index_key}: {e}")))?,
        Err(object_store::Error::NotFound { .. }) => return Ok(Restored::Absent),
        Err(e) => return Err(MirrorError::Store(format!("{index_key}: {e}"))),
    };
    let bad = |what: String| MirrorError::Index {
        key: index_key.clone(),
        what,
    };
    let index: Index = serde_json::from_slice(&index).map_err(|e| bad(e.to_string()))?;
    if index.schema != INDEX_SCHEMA {
        return Err(bad(format!(
            "schema {} is not {INDEX_SCHEMA}",
            index.schema
        )));
    }
    if index.files.len() > MAX_FILES {
        return Err(bad(format!(
            "{} files, over {MAX_FILES}",
            index.files.len()
        )));
    }
    let mut fetched = 0;
    for entry in &index.files {
        let dest = local_path(dir, &entry.path)
            .ok_or_else(|| bad(format!("{} is not a path inside the cache", entry.path)))?;
        if file_matches(&dest, entry.size, &entry.sha256) {
            continue;
        }
        let object = format!("{cache_key}/files/{}", entry.path);
        let accept = |size: u64, sha: &str| {
            if size == entry.size && sha == entry.sha256 {
                Ok(())
            } else {
                Err(format!(
                    "is {size} bytes with sha256 {sha}; the index says {} and {}",
                    entry.size, entry.sha256
                ))
            }
        };
        if fetch(store, &object, &dest, accept).await?.is_none() {
            return Err(MirrorError::Mismatch {
                key: object,
                what: "listed in the index but not in the store".to_owned(),
            });
        }
        fetched += 1;
    }
    Ok(Restored::Fetched(fetched))
}

/// Every regular file under `dir`, as `/`-separated relative paths, sorted; partial downloads
/// are skipped.
fn walk(dir: &Path) -> Result<Vec<String>, MirrorError> {
    let mut out = Vec::new();
    let mut pending = vec![dir.to_path_buf()];
    while let Some(at) = pending.pop() {
        let entries = std::fs::read_dir(&at)
            .map_err(|e| MirrorError::io(format!("listing {}", at.display()), e))?;
        for entry in entries {
            let entry =
                entry.map_err(|e| MirrorError::io(format!("listing {}", at.display()), e))?;
            let kind = entry
                .file_type()
                .map_err(|e| MirrorError::io(format!("reading {}", entry.path().display()), e))?;
            let path = entry.path();
            if kind.is_dir() {
                pending.push(path);
            } else if kind.is_file() && !path.to_string_lossy().ends_with(".partial") {
                let rel = path.strip_prefix(dir).unwrap_or(&path);
                let parts: Vec<_> = rel
                    .components()
                    .map(|c| c.as_os_str().to_string_lossy().into_owned())
                    .collect();
                out.push(parts.join("/"));
                if out.len() > MAX_FILES {
                    return Err(MirrorError::Index {
                        key: dir.display().to_string(),
                        what: format!("the cache holds over {MAX_FILES} files"),
                    });
                }
            }
        }
    }
    out.sort();
    Ok(out)
}

/// Uploads the cache in `dir` to `cache_key`: every file, then the index.
///
/// # Errors
///
/// [`MirrorError::Store`] or an I/O error; nothing is indexed then, so readers see no cache.
pub async fn publish(
    store: &dyn ObjectStore,
    cache_key: &str,
    dir: &Path,
) -> Result<usize, MirrorError> {
    let walked = dir.to_path_buf();
    let paths = tokio::task::spawn_blocking(move || walk(&walked))
        .await
        .map_err(|e| MirrorError::Store(format!("cache walk: {e}")))??;
    let mut files = Vec::with_capacity(paths.len());
    for rel in paths {
        let local = dir.join(&rel);
        let bytes = tokio::fs::read(&local)
            .await
            .map_err(|e| MirrorError::io(format!("reading {}", local.display()), e))?;
        let (size, sha256) = (bytes.len() as u64, hex(&Sha256::digest(&bytes)));
        let object = format!("{cache_key}/files/{rel}");
        store
            .put(&ObjectPath::from(object.as_str()), PutPayload::from(bytes))
            .await
            .map_err(|e| MirrorError::Store(format!("{object}: {e}")))?;
        files.push(IndexEntry {
            path: rel,
            size,
            sha256,
        });
    }
    let count = files.len();
    let index = serde_json::to_vec(&Index {
        schema: INDEX_SCHEMA,
        files,
    })
    .map_err(|e| MirrorError::Store(format!("index: {e}")))?;
    let index_key = format!("{cache_key}/{INDEX}");
    store
        .put(
            &ObjectPath::from(index_key.as_str()),
            PutPayload::from(index),
        )
        .await
        .map_err(|e| MirrorError::Store(format!("{index_key}: {e}")))?;
    Ok(count)
}
