//! An exported model on the device: every tensor of its manifest as FP16, uploaded once.
//!
//! The device arithmetic is FP16 storage (WN-2), so an FP32 export (the oracle mode) is rounded
//! to nearest even on upload, the rounding [`crate::export`] applies to an FP16 export; the two
//! give the same device bits (`tests/cuda_weights.rs`). Every tensor is its own allocation, so
//! each starts on cuBLASLt's 16-byte boundary (cudakit `MATMUL_ALIGNMENT`).

use std::collections::HashMap;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, CudaView};
use half::f16;
use safetensors::Dtype;

use super::DeviceError;
use crate::layout;
use crate::manifest::Dims;
use crate::weights::{ModelWeights, WeightsError};

/// One tensor's values as FP16 bits: the stored bits of an FP16 tensor, an FP32 tensor rounded
/// to nearest even.
///
/// # Errors
///
/// [`WeightsError::Mismatch`] for a name the model does not have, a stored length that is not
/// whole values, or an INT8 tensor (which has no FP16 copy).
pub fn fp16_bits(weights: &ModelWeights, name: &str) -> Result<Vec<u16>, WeightsError> {
    match weights.dtype(name)? {
        Dtype::F16 => {
            let bytes = weights.bytes(name)?;
            if !bytes.len().is_multiple_of(2) {
                return Err(WeightsError::Mismatch(format!(
                    "`{name}` holds an odd number of bytes"
                )));
            }
            Ok(bytes
                .chunks_exact(2)
                .map(|b| u16::from_le_bytes([b[0], b[1]]))
                .collect())
        }
        Dtype::F32 => Ok(weights
            .f32(name)?
            .into_iter()
            .map(|v| f16::from_f32(v).to_bits())
            .collect()),
        other => Err(WeightsError::Mismatch(format!(
            "`{name}` is stored as {other:?}, which has no FP16 device copy"
        ))),
    }
}

/// Every tensor of a model, FP16 on the device, by its [`layout`] name.
#[derive(Debug)]
pub struct DeviceWeights {
    dims: Dims,
    tensors: HashMap<String, CudaSlice<u16>>,
}

impl DeviceWeights {
    /// Uploads every tensor of `weights` on `stream`.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Weights`] for a tensor that cannot be read; the driver's error when an
    /// allocation or copy fails.
    pub fn upload(stream: &Arc<CudaStream>, weights: &ModelWeights) -> Result<Self, DeviceError> {
        let dims = weights.manifest().dims;
        let mut tensors = HashMap::new();
        for (name, _) in layout::tensor_shapes(&dims) {
            let bits = fp16_bits(weights, &name)?;
            tensors.insert(name, stream.clone_htod(&bits)?);
        }
        Ok(Self { dims, tensors })
    }

    /// The model's dimensions.
    #[must_use]
    pub fn dims(&self) -> &Dims {
        &self.dims
    }

    /// The tensor called `name`.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a name the model does not have.
    pub fn get(&self, name: &str) -> Result<CudaView<'_, u16>, DeviceError> {
        self.tensors
            .get(name)
            .map(CudaSlice::as_view)
            .ok_or_else(|| DeviceError::Shape(format!("the model has no tensor `{name}`")))
    }

    /// Decoder (or encoder) layer `layer`'s tensor `part`.
    ///
    /// # Errors
    ///
    /// As [`Self::get`].
    pub fn dec(&self, layer: usize, part: &str) -> Result<CudaView<'_, u16>, DeviceError> {
        self.get(&layout::dec(layer, part))
    }

    /// Encoder layer `layer`'s tensor `part`.
    ///
    /// # Errors
    ///
    /// As [`Self::get`].
    pub fn enc(&self, layer: usize, part: &str) -> Result<CudaView<'_, u16>, DeviceError> {
        self.get(&layout::enc(layer, part))
    }

    /// Device bytes the weights take.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.tensors.values().map(|t| t.len() * 2).sum()
    }
}
