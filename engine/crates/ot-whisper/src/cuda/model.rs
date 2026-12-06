//! [`DeviceModel`]: one model on one GPU, what the encoder and the decode lane share.

use cudakit::Library;
use cudakit::cudarc::driver::CudaView;

use super::DeviceError;
use super::weights::DeviceWeights;
use crate::kernels::WhisperRuntime;
use crate::kernels::enc::{EncoderGlue, Gelu, LN_EPS, Norm};
use crate::manifest::Dims;
use crate::weights::ModelWeights;

/// A model's weights on a runtime's GPU, the plans of its products and the kernels the encoder
/// and the decoder both launch (layer norms, bias fill, GELU).
#[derive(Debug)]
pub struct DeviceModel<'r> {
    pub(super) runtime: &'r WhisperRuntime,
    pub(super) weights: DeviceWeights,
    pub(super) plans: cudakit::MatmulCache,
    pub(super) glue: EncoderGlue,
    pub(super) gelu: Gelu,
}

impl<'r> DeviceModel<'r> {
    /// Uploads `weights`, loads the shared kernels and prepares cuBLASLt.
    ///
    /// # Errors
    ///
    /// [`DeviceError`] when a tensor cannot be read, an area is not built for this device, or a
    /// library, allocation or copy fails.
    pub fn new(runtime: &'r WhisperRuntime, weights: &ModelWeights) -> Result<Self, DeviceError> {
        runtime.gpu().prepare(Library::CublasLt)?;
        let model = Self {
            weights: DeviceWeights::upload(runtime.stream(), weights)?,
            plans: cudakit::MatmulCache::new(None),
            glue: EncoderGlue::load(runtime)?,
            gelu: Gelu::load(runtime)?,
            runtime,
        };
        runtime.stream().synchronize()?;
        Ok(model)
    }

    /// The runtime.
    #[must_use]
    pub fn runtime(&self) -> &'r WhisperRuntime {
        self.runtime
    }

    /// The weights.
    #[must_use]
    pub fn weights(&self) -> &DeviceWeights {
        &self.weights
    }

    /// The model's dimensions.
    #[must_use]
    pub fn dims(&self) -> Dims {
        *self.weights.dims()
    }

    /// The layer norm `(weight, bias)` called `w_name`, `b_name`.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a name the model does not have.
    pub fn norm_tensors(
        &self,
        w_name: &str,
        b_name: &str,
    ) -> Result<(CudaView<'_, u16>, CudaView<'_, u16>), DeviceError> {
        Ok((self.weights.get(w_name)?, self.weights.get(b_name)?))
    }

    /// The glue kernels (`wenc_*`).
    #[must_use]
    pub fn glue(&self) -> &EncoderGlue {
        &self.glue
    }

    /// The GELU kernel.
    #[must_use]
    pub fn gelu(&self) -> &Gelu {
        &self.gelu
    }
}

/// A [`Norm`] over a `(weight, bias)` pair.
#[must_use]
pub fn norm<'a>(pair: &'a (CudaView<'a, u16>, CudaView<'a, u16>)) -> Norm<'a> {
    Norm {
        w: &pair.0,
        b: &pair.1,
        eps: LN_EPS,
    }
}
