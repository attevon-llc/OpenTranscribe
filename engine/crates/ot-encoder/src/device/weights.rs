//! A model's tensors on the device, uploaded once and resident (plan section 6).
//!
//! Every tensor is FP16, rounded to nearest even from the export (an FP16 export round-trips
//! exactly, an FP32 one is rounded as `ot_whisper::cuda::weights` rounds Whisper's), except the
//! ones the heads keep in FP32 ([`crate::program::Program::f32_weights`]: the classifier bias the
//! FP32-output product adds, the `Dense` layer's FP32 product, MPNet's relative bias table). In
//! the FP32 mode ([`Precision::Fp32`]) every tensor stays FP32.
//! Each tensor is its own allocation, so each starts on cuBLASLt's 16-byte boundary.
//!
//! A DeBERTa-v2 model also gets what its passes read and the file does not store: each layer's
//! projections of the relative embeddings ([`crate::reference::relative::derived`], FP16) and
//! `nattn_deberta_rel`'s index table per length bucket
//! (`RelPositions::index_table`, `u32`).

use std::collections::HashMap;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, CudaView};
use half::f16;

use super::device_error;
use crate::error::EncoderError;
use crate::graph;
use crate::layout;
use crate::program::Precision;
use crate::reference::relative;
use crate::weights::TensorSource;

/// A model's tensors on the device, by [`layout`] name.
#[derive(Debug)]
pub struct DeviceWeights {
    half: HashMap<String, CudaSlice<u16>>,
    float: HashMap<String, CudaSlice<f32>>,
    /// `nattn_deberta_rel`'s index table by length bucket.
    index: HashMap<usize, CudaSlice<u32>>,
}

impl DeviceWeights {
    /// Uploads every tensor of `src` on `stream`, `keep_f32` in FP32, or every tensor in FP32
    /// in [`Precision::Fp32`] (the derived relative projections too).
    ///
    /// # Errors
    ///
    /// [`EncoderError::Weights`] for a tensor that cannot be read; [`EncoderError::Device`] when
    /// an allocation or copy fails.
    pub fn upload(
        stream: &Arc<CudaStream>,
        src: &dyn TensorSource,
        keep_f32: &[String],
        precision: Precision,
    ) -> Result<Self, EncoderError> {
        let m = src.manifest();
        let (mut half, mut float) = (HashMap::new(), HashMap::new());
        let stored = layout::manifest_shapes(m)
            .into_iter()
            .map(|(name, _)| src.tensor_f32(&name).map(|v| (name, v)));
        for item in stored.chain(relative::derived(src)?.into_iter().map(Ok)) {
            let (name, values) = item?;
            if precision == Precision::Fp32 || keep_f32.contains(&name) {
                float.insert(name, stream.clone_htod(&values).map_err(device_error)?);
            } else {
                let bits: Vec<u16> = values.iter().map(|v| f16::from_f32(*v).to_bits()).collect();
                half.insert(name, stream.clone_htod(&bits).map_err(device_error)?);
            }
        }
        let mut index = HashMap::new();
        if let Some(positions) = m.relative.and_then(relative::positions) {
            for key in graph::keys(m.max_seq_length) {
                if let std::collections::hash_map::Entry::Vacant(slot) = index.entry(key.bucket) {
                    let table = positions.index_table(key.bucket);
                    slot.insert(stream.clone_htod(&table).map_err(device_error)?);
                }
            }
        }
        Ok(Self { half, float, index })
    }

    /// `nattn_deberta_rel`'s index table for rows of `bucket` tokens.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] for a bucket the model has no table for.
    pub fn index(&self, bucket: usize) -> Result<CudaView<'_, u32>, EncoderError> {
        self.index
            .get(&bucket)
            .map(CudaSlice::as_view)
            .ok_or_else(|| EncoderError::Device(format!("no relative index table for {bucket}")))
    }

    /// The FP16 tensor `name`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] for a name the model has no FP16 tensor of.
    pub fn half(&self, name: &str) -> Result<CudaView<'_, u16>, EncoderError> {
        self.half
            .get(name)
            .map(CudaSlice::as_view)
            .ok_or_else(|| EncoderError::Device(format!("no FP16 tensor `{name}`")))
    }

    /// The FP32 tensor `name`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] for a name the model has no FP32 tensor of.
    pub fn float(&self, name: &str) -> Result<CudaView<'_, f32>, EncoderError> {
        self.float
            .get(name)
            .map(CudaSlice::as_view)
            .ok_or_else(|| EncoderError::Device(format!("no FP32 tensor `{name}`")))
    }

    /// Device bytes the weights take.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.half.values().map(|t| 2 * t.len()).sum::<usize>()
            + self.float.values().map(|t| 4 * t.len()).sum::<usize>()
            + self.index.values().map(|t| 4 * t.len()).sum::<usize>()
    }
}
