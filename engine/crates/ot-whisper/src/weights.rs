//! Loading exported weights: checked before anything is uploaded, uploaded once per process.
//!
//! [`ModelWeights::open`] maps `weights.safetensors` read-only ([`crate::st`]) and refuses the
//! file unless every tensor is the one the manifest names, with the shape [`crate::layout`]
//! gives for the manifest's dimensions, the manifest's storage type, and the manifest's sha256.
//! A model that passes is uploaded through an [`UploadRegistry`], which keeps one device copy per
//! model for as long as anyone holds it (scriptrs keeps one `CudaModel` behind an `Arc` the same
//! way, `src/cuda/model.rs`).

use std::collections::BTreeSet;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError, Weak};

use safetensors::Dtype;
use safetensors::tensor::TensorView;
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::export::hex;
use crate::layout;
use crate::manifest::{MANIFEST_FORMAT, Manifest, ManifestError, WEIGHTS_FILE};
use crate::st::{MappedSafetensors, StError, view_to_f32};

/// Weights that cannot be used, with the tensor that failed.
#[derive(Debug, Error)]
pub enum WeightsError {
    /// The manifest is unreadable or inconsistent.
    #[error(transparent)]
    Manifest(#[from] ManifestError),
    /// The weights file is unreadable.
    #[error(transparent)]
    File(#[from] StError),
    /// The file does not match the manifest.
    #[error("{WEIGHTS_FILE}: {0}")]
    Mismatch(String),
}

/// An exported model, verified and mapped.
#[derive(Debug)]
pub struct ModelWeights {
    manifest: Manifest,
    file: MappedSafetensors,
    digest: String,
}

impl ModelWeights {
    /// Opens `dir/manifest.json` and `dir/weights.safetensors` and verifies every tensor.
    ///
    /// Hashing reads the whole file once, every tensor's bytes on up to `HASH_THREADS`
    /// threads; it is part of loading because a truncated or swapped file must fail here, not as
    /// wrong tokens later.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] naming the first tensor that is missing, extra, of the wrong type or
    /// shape, or whose hash differs.
    pub fn open(dir: &Path) -> Result<Self, WeightsError> {
        let manifest = Manifest::load(dir)?;
        let file = MappedSafetensors::open(&dir.join(WEIGHTS_FILE))?;
        let digest = verify(&manifest, &file)?;
        Ok(Self {
            manifest,
            file,
            digest,
        })
    }

    /// The manifest.
    #[must_use]
    pub fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    /// The model's identity: sha256 over its sorted `(name, tensor sha256)` table. Equal digests
    /// mean equal weights, whatever the directory.
    #[must_use]
    pub fn digest(&self) -> &str {
        &self.digest
    }

    /// One tensor's stored little-endian bytes, borrowed from the mapping.
    ///
    /// # Errors
    ///
    /// [`WeightsError::Mismatch`] for a name the model does not have.
    pub fn bytes(&self, name: &str) -> Result<&[u8], WeightsError> {
        let parsed = self.file.tensors()?;
        let view = parsed
            .tensor(name)
            .map_err(|e| WeightsError::Mismatch(format!("`{name}`: {e}")))?;
        Ok(view.data())
    }

    /// One tensor's stored type.
    ///
    /// # Errors
    ///
    /// [`WeightsError::Mismatch`] for a name the model does not have.
    pub(crate) fn dtype(&self, name: &str) -> Result<Dtype, WeightsError> {
        let parsed = self.file.tensors()?;
        let view = parsed
            .tensor(name)
            .map_err(|e| WeightsError::Mismatch(format!("`{name}`: {e}")))?;
        Ok(view.dtype())
    }

    /// One tensor as `f32` (exact from either float storage type), for the host reference.
    ///
    /// # Errors
    ///
    /// [`WeightsError::Mismatch`] for a name the model does not have.
    pub fn f32(&self, name: &str) -> Result<Vec<f32>, WeightsError> {
        let parsed = self.file.tensors()?;
        let view = parsed
            .tensor(name)
            .map_err(|e| WeightsError::Mismatch(format!("`{name}`: {e}")))?;
        view_to_f32(&view).ok_or_else(|| WeightsError::Mismatch(format!("`{name}` is not float")))
    }
}

fn verify(manifest: &Manifest, file: &MappedSafetensors) -> Result<String, WeightsError> {
    let mismatch = |m: String| Err(WeightsError::Mismatch(m));
    let parsed = file.tensors()?;
    let format = file.metadata("format")?;
    if format.as_deref() != Some(MANIFEST_FORMAT) {
        return mismatch(format!(
            "metadata format is {format:?}, expected {MANIFEST_FORMAT}"
        ));
    }
    let expected = layout::stored_tensors(&manifest.dims, manifest.dtype);
    let listed: BTreeSet<&str> = manifest.tensors.keys().map(String::as_str).collect();
    let in_file: BTreeSet<&str> = parsed.names().into_iter().collect();
    let in_layout: BTreeSet<&str> = expected.iter().map(|(n, _, _)| n.as_str()).collect();
    if let Some(name) = in_layout.symmetric_difference(&listed).next() {
        return mismatch(format!(
            "`{name}` is in only one of the layout and the manifest"
        ));
    }
    if let Some(name) = in_file.symmetric_difference(&listed).next() {
        return mismatch(format!(
            "`{name}` is in only one of the file and the manifest"
        ));
    }
    let mut views = Vec::with_capacity(expected.len());
    for (name, _, _) in &expected {
        views.push(
            parsed
                .tensor(name)
                .map_err(|e| WeightsError::Mismatch(format!("`{name}`: {e}")))?,
        );
    }
    let digests = tensor_digests(&views);
    let mut table = Sha256::new();
    for (((name, shape, dtype), view), sha) in expected.iter().zip(&views).zip(digests) {
        let entry = &manifest.tensors[name];
        if view.shape() != shape.as_slice() || entry.shape != *shape {
            return mismatch(format!(
                "`{name}` has shape {:?} in the file and {:?} in the manifest; the dimensions give {shape:?}",
                view.shape(),
                entry.shape
            ));
        }
        if view.dtype() != *dtype {
            return mismatch(format!(
                "`{name}` is {:?}, the manifest says {dtype:?}",
                view.dtype()
            ));
        }
        if sha != entry.sha256 {
            return mismatch(format!(
                "`{name}` has sha256 {sha}, the manifest says {}",
                entry.sha256
            ));
        }
    }
    for (name, entry) in &manifest.tensors {
        table.update(name.as_bytes());
        table.update(entry.sha256.as_bytes());
    }
    Ok(hex(&table.finalize()))
}

/// At most this many threads hash one model's tensors. SHA-256 in software runs at a few hundred
/// MB/s per core, so one thread made a large model's check take about 13 s and the engine's start
/// check its sixteen on-demand models one after another (about 3 min on an RTX 3080 Ti host,
/// 2026-12-08); eight threads reach what a local NVMe disk reads, and leave the rest of the CPU
/// to whatever runs beside a model installed while the engine serves.
const HASH_THREADS: usize = 8;

/// The sha256 of each view's bytes (lower-case hex), in the views' order, hashed on up to
/// [`HASH_THREADS`] scoped threads that take the next tensor as they finish one. Every byte is
/// still hashed; only the order the work is done in changes, so the check is the one it was.
fn tensor_digests(views: &[TensorView<'_>]) -> Vec<String> {
    let threads = std::thread::available_parallelism()
        .map_or(1, std::num::NonZeroUsize::get)
        .min(HASH_THREADS)
        .min(views.len());
    if threads <= 1 {
        return views
            .iter()
            .map(|v| hex(&Sha256::digest(v.data())))
            .collect();
    }
    let next = AtomicUsize::new(0);
    let mut digests = vec![String::new(); views.len()];
    let done: Vec<Vec<(usize, String)>> = std::thread::scope(|scope| {
        let workers: Vec<_> = (0..threads)
            .map(|_| {
                scope.spawn(|| {
                    let mut out = Vec::new();
                    loop {
                        let i = next.fetch_add(1, Ordering::Relaxed);
                        let Some(view) = views.get(i) else { break out };
                        out.push((i, hex(&Sha256::digest(view.data()))));
                    }
                })
            })
            .collect();
        workers
            .into_iter()
            .map(|w| {
                w.join()
                    .unwrap_or_else(|panic| std::panic::resume_unwind(panic))
            })
            .collect()
    });
    for (i, sha) in done.into_iter().flatten() {
        digests[i] = sha;
    }
    digests
}

/// One device copy per model per registry: the first caller uploads, later callers share it,
/// and the copy is freed when the last holder drops it.
///
/// Keep one registry per device in a `static`. The lock is held across an upload so two
/// threads loading the same model upload it once; loads of different models are serialised,
/// which costs nothing because uploads share one PCIe link.
#[derive(Debug)]
pub struct UploadRegistry<D> {
    loaded: Mutex<Vec<(String, Weak<D>)>>,
}

impl<D> Default for UploadRegistry<D> {
    fn default() -> Self {
        Self::new()
    }
}

impl<D> UploadRegistry<D> {
    /// An empty registry, usable in a `static`.
    #[must_use]
    pub const fn new() -> Self {
        Self {
            loaded: Mutex::new(Vec::new()),
        }
    }

    /// The live device copy of `weights`, or the result of `upload` if there is none.
    ///
    /// # Errors
    ///
    /// Whatever `upload` returns; nothing is registered then.
    pub fn get_or_upload<E>(
        &self,
        weights: &ModelWeights,
        upload: impl FnOnce(&ModelWeights) -> Result<D, E>,
    ) -> Result<Arc<D>, E> {
        // A panic inside an earlier upload left no entry behind, so the list is still valid.
        let mut loaded = self.loaded.lock().unwrap_or_else(PoisonError::into_inner);
        loaded.retain(|(_, copy)| copy.strong_count() > 0);
        if let Some(live) = loaded
            .iter()
            .find(|(digest, _)| digest == weights.digest())
            .and_then(|(_, copy)| copy.upgrade())
        {
            return Ok(live);
        }
        let copy = Arc::new(upload(weights)?);
        loaded.push((weights.digest().to_string(), Arc::downgrade(&copy)));
        Ok(copy)
    }
}
