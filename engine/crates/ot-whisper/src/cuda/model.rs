//! [`DeviceModel`]: one model on one GPU, what the encoder and the decode lane share.

use std::sync::Arc;

use cudakit::Library;
use cudakit::cudarc::driver::CudaView;

use super::DeviceError;
use super::tune::TunedPlans;
use super::weights::DeviceWeights;
use crate::kernels::WhisperRuntime;
use crate::kernels::enc::{EncoderGlue, Gelu, LN_EPS, Norm};
use crate::manifest::Dims;
use crate::observe::{Direction, ModelObserver, NoObserver, TransferKind};
use crate::tune::{Origin, TuneError, TuneKey, TuneTable};
use crate::weights::ModelWeights;

/// A model's weights on a runtime's GPU, the plans of its products and the kernels the encoder
/// and the decoder both launch (layer norms, bias fill, GELU).
#[derive(Debug)]
pub struct DeviceModel<'r> {
    pub(super) runtime: &'r WhisperRuntime,
    pub(super) weights: DeviceWeights,
    pub(super) plans: TunedPlans,
    pub(super) glue: EncoderGlue,
    pub(super) gelu: Gelu,
    pub(super) observer: Arc<dyn ModelObserver>,
}

/// How a [`DeviceModel`] is set up beyond its weights.
#[derive(Debug, Clone)]
pub struct ModelOptions {
    /// Where the model reports its copies.
    pub observer: Arc<dyn ModelObserver>,
    /// Persisted GEMM algorithms (WN-9); `None` takes the heuristic's first and stores nothing.
    pub tune: Option<TuneOptions>,
}

/// Where a model's tune file lives and how a missing algorithm is chosen.
#[derive(Debug, Clone)]
pub struct TuneOptions {
    /// The models volume; the file is `<models>/engine/tune/<key>.json`.
    pub models: std::path::PathBuf,
    /// Timing of a product the file lacks; `None` takes the heuristic's first.
    pub tuning: Option<cudakit::Tuning>,
}

impl Default for ModelOptions {
    fn default() -> Self {
        Self {
            observer: Arc::new(NoObserver),
            tune: None,
        }
    }
}

impl<'r> DeviceModel<'r> {
    /// Uploads `weights`, loads the shared kernels and prepares cuBLASLt.
    ///
    /// # Errors
    ///
    /// [`DeviceError`] when a tensor cannot be read, an area is not built for this device, or a
    /// library, allocation or copy fails.
    pub fn new(runtime: &'r WhisperRuntime, weights: &ModelWeights) -> Result<Self, DeviceError> {
        Self::with_options(runtime, weights, ModelOptions::default())
    }

    /// [`Self::new`] with `options`.
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub fn with_options(
        runtime: &'r WhisperRuntime,
        weights: &ModelWeights,
        options: ModelOptions,
    ) -> Result<Self, DeviceError> {
        let gpu = runtime.gpu();
        gpu.prepare(Library::CublasLt)?;
        let plans = match &options.tune {
            None => TunedPlans::heuristic(),
            Some(tune) => {
                let key = TuneKey {
                    device: gpu.context().name()?,
                    cublaslt_version: gpu.cublaslt_version()?,
                    model: weights.digest().to_owned(),
                };
                TunedPlans::persisted(TuneTable::open(&tune.models, key), tune.tuning)
            }
        };
        let device_weights = DeviceWeights::upload(runtime.stream(), weights)?;
        options.observer.transfer(
            Direction::H2d,
            TransferKind::Weights,
            device_weights.bytes() as u64,
        );
        let model = Self {
            weights: device_weights,
            plans,
            glue: EncoderGlue::load(runtime)?,
            gelu: Gelu::load(runtime)?,
            observer: options.observer,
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

    /// How the tune file was found, on a model with one.
    #[must_use]
    pub fn tune_origin(&self) -> Option<Origin> {
        self.plans.origin()
    }

    /// Writes the tune file when a product was tuned since the model loaded (after its eager
    /// run); whether it wrote.
    ///
    /// # Errors
    ///
    /// [`TuneError`] when the file cannot be written.
    pub fn save_tuning(&self) -> Result<bool, TuneError> {
        self.plans.save()
    }

    /// Where the model reports its copies.
    #[must_use]
    pub fn observer(&self) -> &dyn ModelObserver {
        &*self.observer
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
