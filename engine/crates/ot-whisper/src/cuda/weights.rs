//! An exported model on the device: every tensor of its manifest as FP16 (an INT8 export's
//! INT8 products as INT8 with their scales), uploaded once.
//!
//! The device arithmetic is FP16 storage, so an FP32 export (the oracle mode) is rounded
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

/// An INT8 weight on the device with its FP32 scale per output row ([`crate::quant`]).
#[derive(Debug)]
pub struct Int8Weight {
    /// `[outputs][inputs]` INT8.
    pub q: CudaSlice<i8>,
    /// `[outputs]`.
    pub scale: CudaSlice<f32>,
}

/// Every tensor of a model on the device by its [`layout`] name: FP16, except the INT8
/// products of an INT8 export (`layout::int8_products`), which have no FP16 copy.
#[derive(Debug)]
pub struct DeviceWeights {
    dims: Dims,
    tensors: HashMap<String, CudaSlice<u16>>,
    int8: HashMap<String, Int8Weight>,
}

impl DeviceWeights {
    /// Uploads every tensor of `weights` on `stream`.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Weights`] for a tensor that cannot be read; the driver's error when an
    /// allocation or copy fails.
    pub(crate) fn upload(
        stream: &Arc<CudaStream>,
        weights: &ModelWeights,
    ) -> Result<Self, DeviceError> {
        let dims = weights.manifest().dims;
        let mut tensors = HashMap::new();
        let mut int8 = HashMap::new();
        for (name, _) in layout::tensor_shapes(&dims) {
            if weights.dtype(&name)? == Dtype::I8 {
                let q: Vec<i8> = weights
                    .bytes(&name)?
                    .iter()
                    .map(|b| i8::from_le_bytes([*b]))
                    .collect();
                let scale = weights.f32(&layout::qscale(&name))?;
                let weight = Int8Weight {
                    q: stream.clone_htod(&q)?,
                    scale: stream.clone_htod(&scale)?,
                };
                int8.insert(name, weight);
            } else {
                let bits = fp16_bits(weights, &name)?;
                tensors.insert(name, stream.clone_htod(&bits)?);
            }
        }
        Ok(Self {
            dims,
            tensors,
            int8,
        })
    }

    /// The INT8 weight called `name`, when the export stores it so.
    #[must_use]
    pub fn int8(&self, name: &str) -> Option<&Int8Weight> {
        self.int8.get(name)
    }

    /// Whether any weight is INT8 (an INT8 export).
    #[cfg(feature = "int8")]
    #[must_use]
    pub(crate) fn has_int8(&self) -> bool {
        !self.int8.is_empty()
    }

    /// The model's dimensions.
    #[must_use]
    pub(crate) fn dims(&self) -> &Dims {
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
    pub(crate) fn bytes(&self) -> usize {
        let int8: usize = self
            .int8
            .values()
            .map(|w| w.q.len() + w.scale.len() * 4)
            .sum();
        self.tensors.values().map(|t| t.len() * 2).sum::<usize>() + int8
    }
}
