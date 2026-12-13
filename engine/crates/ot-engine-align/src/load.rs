//! Loading an alignment model set (`<models root>/align-<lang>/<revision>`, a Hugging Face
//! `Wav2Vec2ForCTC` snapshot as published) on the host or a card, as the gender model is
//! loaded: exported in memory, nothing converted on disk.

use std::path::Path;

use ot_encoder::export::{ExportOptions, describe_encoder, export_encoder};
use ot_encoder::families::wav2vec2::{self, DeviceWav2vec2};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::reference::wav2vec2::HostWav2vec2;
use ot_encoder::{AudioBackend, EncoderError};

use crate::aligner::{AlignError, Aligner};

/// Where the model runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AlignDevice {
    /// The FP32 host reference.
    Host,
    /// The CUDA path (FP16 storage, FP32 accumulation) on visible device `ordinal`.
    Cuda {
        /// The visible device.
        ordinal: usize,
    },
}

/// Where the weights came from, recorded in the exported manifest.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AlignProvenance {
    /// Hugging Face repository of the set.
    pub repository: String,
    /// Pinned revision.
    pub revision: String,
    /// SPDX licence id.
    pub license: String,
}

fn options(provenance: &AlignProvenance, device: AlignDevice) -> ExportOptions {
    ExportOptions {
        dtype: match device {
            AlignDevice::Host => WeightDtype::F32,
            AlignDevice::Cuda { .. } => WeightDtype::F16,
        },
        repository: Some(provenance.repository.clone()),
        revision: Some(provenance.revision.clone()),
        license: provenance.license.clone(),
    }
}

/// Device bytes the set in `dir` takes on a card, from its JSON files alone (the weights are not
/// read): what the engine leases for the model before it loads it. It is what the model's shapes
/// decide plus the libraries' own memory
/// ([`leased_bytes`](ot_encoder::families::wav2vec2::leased_bytes)); the CUDA context is not in
/// it.
///
/// # Errors
///
/// [`AlignError::Model`] for a set whose files cannot be read or describe no wav2vec2 model.
pub fn device_bytes(dir: &Path, provenance: &AlignProvenance) -> Result<u64, AlignError> {
    let model = |e: &dyn std::fmt::Display| AlignError::Model(format!("{}: {e}", dir.display()));
    let manifest = describe_encoder(dir, &options(provenance, AlignDevice::Cuda { ordinal: 0 }))
        .map_err(|e| model(&e))?;
    wav2vec2::leased_bytes(&manifest).map_err(|e| model(&e))
}

/// The aligner over the set in `dir` on `device`, with chunks of at most `max_chunk_s`.
///
/// # Errors
///
/// [`AlignError::Model`] for a set that cannot be read or is not a CTC model, and
/// [`AlignError::Device`] when the device or its kernels cannot be loaded.
pub fn load_aligner(
    dir: &Path,
    provenance: &AlignProvenance,
    device: AlignDevice,
    max_chunk_s: f64,
) -> Result<Aligner, AlignError> {
    let model = |e: &dyn std::fmt::Display| AlignError::Model(format!("{}: {e}", dir.display()));
    let exported = export_encoder(dir, &options(provenance, device)).map_err(|e| model(&e))?;
    let backend: Box<dyn AudioBackend> = match device {
        AlignDevice::Host => Box::new(HostWav2vec2::new(&exported).map_err(|e| model(&e))?),
        AlignDevice::Cuda { ordinal } => Box::new(
            DeviceWav2vec2::open(ordinal, &exported).map_err(|e| match e {
                EncoderError::Device(m) => AlignError::Device(m),
                other => model(&other),
            })?,
        ),
    };
    Aligner::new(backend, max_chunk_s)
}
