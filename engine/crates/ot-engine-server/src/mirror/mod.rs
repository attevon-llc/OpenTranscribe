//! The model and kernel-cache mirror (`[mirror]` of the engine config): an S3-compatible copy of
//! the models root and of the CUDA kernel cache, read at boot so an engine on another host, or a
//! further card of a fleet, does not download the weights and compile its kernels again.
//!
//! - [`models`]: every locked set of the embedded manifest that the mirror holds is copied into
//!   the models root, each file checked against the manifest's size and sha256 while it is
//!   written; a file that differs refuses the start. A set already verified here (the marker of
//!   `ot-engine models verify`) is not read at all. A copied set is then verified, which writes
//!   the marker the serving process reads, and the engine runs offline from there.
//! - [`kernel_cache`]: the driver's JIT cache (`CUDA_CACHE_PATH`) under a key made of the driver
//!   version and the kernel family, because a driver change invalidates the cache (NVIDIA CUDA
//!   environment variables, `CUDA_CACHE_PATH`:
//!   <https://docs.nvidia.com/cuda/cuda-c-programming-guide/index.html#env-vars>). An index of
//!   every file with its sha256 is written last and read first, so a reader never sees half a
//!   cache. After a cold start, with `publish_kernel_cache`, the engine uploads its own.
//!
//! Unset (`mirror.endpoint` empty) nothing here runs. The store is `object_store`'s S3 client,
//! built as the media sources build theirs (`ot_engine_audio::source::s3_store`): signing,
//! retries and timeouts are the crate's (<https://docs.rs/object_store/0.14.2/object_store/>).

pub mod kernel_cache;
pub mod models;

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use futures_util::StreamExt as _;
use object_store::path::Path as ObjectPath;
use object_store::{ObjectStore, ObjectStoreExt as _};
use ot_engine_audio::source::{S3Config, s3_store};
use ot_engine_config::MirrorConfig;
use ot_engine_gpu::{NvmlLib, NvmlSource as _};
use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt as _;

use crate::models::manifest::Manifest;
use crate::models::{ModelsError, hex};

/// Connect timeout of the mirror's client.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
/// Bound on uploading a kernel cache after the start; the engine serves meanwhile.
const PUBLISH_TIMEOUT: Duration = Duration::from_secs(600);
/// The driver's JIT cache directory (NVIDIA CUDA environment variables).
const CUDA_CACHE_PATH: &str = "CUDA_CACHE_PATH";

/// What can go wrong reading or writing the mirror.
#[derive(Debug, thiserror::Error)]
pub enum MirrorError {
    /// The store could not be built or answered an error.
    #[error("mirror: {0}")]
    Store(String),
    /// An object is not what the manifest or the index pins: the start is refused.
    #[error("mirror object {key}: {what}")]
    Mismatch {
        /// The object key.
        key: String,
        /// What differs.
        what: String,
    },
    /// The kernel-cache index is malformed or names a path outside the cache.
    #[error("kernel-cache index {key}: {what}")]
    Index {
        /// The index key.
        key: String,
        /// What is wrong.
        what: String,
    },
    /// Provisioning the copied files failed.
    #[error(transparent)]
    Models(#[from] ModelsError),
    /// A local file could not be read or written.
    #[error("{context}: {source}")]
    Io {
        /// What was being done.
        context: String,
        /// The error.
        source: std::io::Error,
    },
}

impl MirrorError {
    fn io(context: impl Into<String>, source: std::io::Error) -> Self {
        Self::Io {
            context: context.into(),
            source,
        }
    }
}

/// The store `cfg` names.
///
/// # Errors
///
/// [`MirrorError::Store`] when a credential file cannot be read or the client cannot be built.
pub(crate) fn store(cfg: &MirrorConfig) -> Result<Arc<dyn ObjectStore>, MirrorError> {
    s3_store(&S3Config {
        endpoint: cfg.endpoint.clone(),
        bucket: cfg.bucket.clone(),
        region: cfg.region.clone(),
        access_key_file: PathBuf::from(&cfg.access_key_file),
        secret_key_file: PathBuf::from(&cfg.secret_key_file),
        allow_http: cfg.allow_http,
        connect_timeout: CONNECT_TIMEOUT,
        request_timeout: Duration::from_secs(cfg.request_timeout_s),
        max_retries: usize::try_from(cfg.max_retries).unwrap_or(usize::MAX),
    })
    .map_err(|e| MirrorError::Store(e.to_string()))
}

/// Downloads `key` to `dest` when it is there: `Ok(None)` when the store has no such object,
/// else its size and sha256. The bytes go to a `.partial` file next to `dest`, named for this
/// process so engines sharing a directory never write the same one, and are moved into place
/// only when `accept` takes the size and hash; otherwise the partial file is removed and
/// `accept`'s refusal is returned.
async fn fetch(
    store: &dyn ObjectStore,
    key: &str,
    dest: &Path,
    accept: impl FnOnce(u64, &str) -> Result<(), String>,
) -> Result<Option<(u64, String)>, MirrorError> {
    let result = match store.get(&ObjectPath::from(key)).await {
        Ok(r) => r,
        Err(object_store::Error::NotFound { .. }) => return Ok(None),
        Err(e) => return Err(MirrorError::Store(format!("{key}: {e}"))),
    };
    if let Some(parent) = dest.parent() {
        tokio::fs::create_dir_all(parent)
            .await
            .map_err(|e| MirrorError::io(format!("creating {}", parent.display()), e))?;
    }
    let partial = partial_path(dest);
    let mut file = tokio::fs::File::create(&partial)
        .await
        .map_err(|e| MirrorError::io(format!("creating {}", partial.display()), e))?;
    let mut hasher = Sha256::new();
    let mut size = 0_u64;
    let mut stream = result.into_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|e| MirrorError::Store(format!("{key}: {e}")))?;
        hasher.update(&chunk);
        size += chunk.len() as u64;
        file.write_all(&chunk)
            .await
            .map_err(|e| MirrorError::io(format!("writing {}", partial.display()), e))?;
    }
    file.sync_all()
        .await
        .map_err(|e| MirrorError::io(format!("flushing {}", partial.display()), e))?;
    drop(file);
    let sha = hex(&hasher.finalize());
    if let Err(what) = accept(size, &sha) {
        let _ = tokio::fs::remove_file(&partial).await;
        return Err(MirrorError::Mismatch {
            key: key.to_owned(),
            what,
        });
    }
    tokio::fs::rename(&partial, dest)
        .await
        .map_err(|e| MirrorError::io(format!("moving {} into place", dest.display()), e))?;
    Ok(Some((size, sha)))
}

fn partial_path(dest: &Path) -> PathBuf {
    let name = dest
        .file_name()
        .map_or_else(String::new, |n| n.to_string_lossy().into_owned());
    dest.with_file_name(format!("{name}.mirror-{}.partial", std::process::id()))
}

/// `<prefix>/<rest>`, or `<rest>` with no prefix.
fn key(prefix: &str, rest: &str) -> String {
    if prefix.is_empty() {
        rest.to_owned()
    } else {
        format!("{prefix}/{rest}")
    }
}

/// What the boot sync leaves for after the start: a kernel cache to publish after a cold JIT.
#[derive(Default)]
pub struct Boot {
    publish: Option<(Arc<dyn ObjectStore>, String, PathBuf)>,
}

impl std::fmt::Debug for Boot {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Boot")
            .field("publish_kernel_cache", &self.publish.is_some())
            .finish_non_exhaustive()
    }
}

impl Boot {
    /// Uploads this engine's kernel cache in the background, bounded by ten minutes, when the
    /// start found none in the mirror and `mirror.publish_kernel_cache` asks for it. Call once
    /// the models are loaded: their kernels are compiled by then.
    pub fn publish_in_background(self) {
        let Some((store, cache_key, dir)) = self.publish else {
            return;
        };
        tokio::spawn(async move {
            let upload = kernel_cache::publish(store.as_ref(), &cache_key, &dir);
            match tokio::time::timeout(PUBLISH_TIMEOUT, upload).await {
                Ok(Ok(files)) => tracing::info!(%cache_key, files, "kernel cache published"),
                Ok(Err(e)) => tracing::warn!(%cache_key, error = %e, "kernel cache not published"),
                Err(_) => tracing::warn!(%cache_key, "kernel cache publish timed out"),
            }
        });
    }
}

/// The NVIDIA driver version, or `None` on a host without NVML.
fn driver_version() -> Option<String> {
    match NvmlLib::load() {
        Ok(Some(nvml)) => nvml.driver_version().ok(),
        _ => None,
    }
}

/// Syncs the weights and the kernel cache from the mirror `cfg` names, before any model loads.
/// `family` is the build's kernel family (`fleet.family`), a part of the kernel-cache key.
///
/// # Errors
///
/// [`MirrorError`] for a store that cannot be built or read, or an object that is not what the
/// manifest or the cache index pins: the engine does not start.
pub async fn boot(cfg: &MirrorConfig, family: &str) -> Result<Boot, MirrorError> {
    let mut boot = Boot::default();
    if !cfg.enabled() {
        return Ok(boot);
    }
    let store = store(cfg)?;
    if !cfg.models_prefix.is_empty() {
        let manifest = Manifest::embedded()?;
        let root = Path::new(&cfg.models_root);
        let sync = models::sync(store.as_ref(), &cfg.models_prefix, root, &manifest).await?;
        for (set, why) in &sync.unverified {
            tracing::warn!(%set, %why, "mirrored set not verified");
        }
        tracing::info!(
            copied = ?sync.copied,
            present = ?sync.present,
            absent = ?sync.absent,
            acceptances = sync.acceptances_copied,
            "models synced from the mirror"
        );
    }
    if cfg.kernel_cache_prefix.is_empty() {
        return Ok(boot);
    }
    let dir = std::env::var_os(CUDA_CACHE_PATH).map(PathBuf::from);
    let driver = tokio::task::spawn_blocking(driver_version)
        .await
        .ok()
        .flatten();
    let (Some(dir), Some(driver), false) = (dir, driver, family.is_empty()) else {
        tracing::warn!(
            "kernel cache not synced: it needs CUDA_CACHE_PATH, an NVIDIA driver and fleet.family"
        );
        return Ok(boot);
    };
    let cache_key = kernel_cache::cache_key(&cfg.kernel_cache_prefix, &driver, family);
    match kernel_cache::restore(store.as_ref(), &cache_key, &dir).await? {
        kernel_cache::Restored::Fetched(files) => {
            tracing::info!(%cache_key, files, "kernel cache restored from the mirror");
        }
        kernel_cache::Restored::Absent => {
            tracing::info!(%cache_key, "no kernel cache in the mirror: a cold start");
            if cfg.publish_kernel_cache {
                boot.publish = Some((store, cache_key, dir));
            }
        }
    }
    Ok(boot)
}
