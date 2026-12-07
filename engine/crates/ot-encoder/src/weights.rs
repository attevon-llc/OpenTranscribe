//! Loading exported weights, checked against the manifest before anything reads them.
//!
//! [`EncoderWeights::open`] maps `weights.safetensors` read-only through `ot_whisper::st` (the
//! one safetensors mapping of the workspace) and refuses the file unless every tensor is the one
//! the manifest names, with the shape [`crate::layout`] gives for the manifest's family,
//! dimensions and head, the manifest's storage type, and the manifest's sha256. This is the
//! check `ot_whisper::weights` makes for Whisper, against this crate's layout.
//!
//! [`TensorSource`] is how the reference and the backends read weights: from a verified export
//! on disk, or from an in-memory [`crate::export::Exported`] (the bench and the tests).

use std::collections::BTreeSet;
use std::path::Path;

use ot_whisper::export::hex;
use ot_whisper::manifest::WeightDtype;
use ot_whisper::st::{MappedSafetensors, StError, view_to_f32};
use safetensors::Dtype;
use sha2::{Digest, Sha256};
use thiserror::Error;

use crate::layout;
use crate::manifest::{MANIFEST_FORMAT, Manifest, ManifestError, WEIGHTS_FILE};

/// Weights that cannot be used, with the tensor that failed.
#[derive(Debug, Error)]
pub enum WeightsError {
    /// The manifest is unreadable or inconsistent.
    #[error(transparent)]
    Manifest(#[from] ManifestError),
    /// The weights file is unreadable.
    #[error(transparent)]
    File(#[from] StError),
    /// The file does not match the manifest, or a tensor is absent.
    #[error("{WEIGHTS_FILE}: {0}")]
    Mismatch(String),
}

/// Where the reference and the backends read weights from.
pub trait TensorSource {
    /// The model's manifest.
    fn manifest(&self) -> &Manifest;

    /// One tensor as `f32`, exact from either storage type.
    ///
    /// # Errors
    ///
    /// [`WeightsError::Mismatch`] for a name the model does not have.
    fn tensor_f32(&self, name: &str) -> Result<Vec<f32>, WeightsError>;
}

/// An exported model, verified and mapped.
#[derive(Debug)]
pub struct EncoderWeights {
    manifest: Manifest,
    file: MappedSafetensors,
    digest: String,
}

impl EncoderWeights {
    /// Opens `dir/manifest.json` and `dir/weights.safetensors` and verifies every tensor.
    ///
    /// Hashing reads the whole file once (about 1 s per GB); a truncated or swapped file must
    /// fail here, not as wrong scores later.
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

    /// The model's identity: sha256 over its sorted `(name, tensor sha256)` table.
    #[must_use]
    pub fn digest(&self) -> &str {
        &self.digest
    }

    /// One tensor's stored little-endian bytes, borrowed from the mapping (the device upload).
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
}

impl TensorSource for EncoderWeights {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn tensor_f32(&self, name: &str) -> Result<Vec<f32>, WeightsError> {
        let parsed = self.file.tensors()?;
        let view = parsed
            .tensor(name)
            .map_err(|e| WeightsError::Mismatch(format!("`{name}`: {e}")))?;
        view_to_f32(&view).ok_or_else(|| WeightsError::Mismatch(format!("`{name}` is not float")))
    }
}

/// The digest of a tensor table: sha256 over the sorted `(name, sha256)` pairs.
#[must_use]
pub fn table_digest(manifest: &Manifest) -> String {
    let mut table = Sha256::new();
    for (name, entry) in &manifest.tensors {
        table.update(name.as_bytes());
        table.update(entry.sha256.as_bytes());
    }
    hex(&table.finalize())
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
    let expected = layout::manifest_shapes(manifest);
    let listed: BTreeSet<&str> = manifest.tensors.keys().map(String::as_str).collect();
    let in_file: BTreeSet<&str> = parsed.names().into_iter().collect();
    let in_layout: BTreeSet<&str> = expected.iter().map(|(n, _)| n.as_str()).collect();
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
    let dtype = match manifest.dtype {
        WeightDtype::F16 => Dtype::F16,
        WeightDtype::F32 => Dtype::F32,
        WeightDtype::I8 => return mismatch("an encoder export is never INT8".into()),
    };
    for (name, shape) in &expected {
        let entry = manifest
            .tensors
            .get(name)
            .ok_or_else(|| WeightsError::Mismatch(format!("`{name}` is not in the manifest")))?;
        let view = parsed
            .tensor(name)
            .map_err(|e| WeightsError::Mismatch(format!("`{name}`: {e}")))?;
        if view.shape() != shape.as_slice() || entry.shape != *shape {
            return mismatch(format!(
                "`{name}` has shape {:?} in the file and {:?} in the manifest; the dimensions give {shape:?}",
                view.shape(),
                entry.shape
            ));
        }
        if view.dtype() != dtype {
            return mismatch(format!(
                "`{name}` is {:?}, the manifest says {dtype:?}",
                view.dtype()
            ));
        }
        let sha = hex(&Sha256::digest(view.data()));
        if sha != entry.sha256 {
            return mismatch(format!(
                "`{name}` has sha256 {sha}, the manifest says {}",
                entry.sha256
            ));
        }
    }
    Ok(table_digest(manifest))
}
