//! [`DeviceModel`]: one model on one GPU, what the encoder and the decode lane share.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use cudakit::cudarc::driver::CudaView;
use cudakit::{Library, Matmul, MatmulPlan};

use super::DeviceError;
use super::bias_form::BiasForm;
use super::invariant::{InvariantPlans, ProductKey};
use super::rows::{RowSets, Site};
use super::weights::DeviceWeights;
use crate::kernels::WhisperRuntime;
use crate::kernels::enc::{EncoderGlue, Gelu, LN_EPS, Norm};
use crate::manifest::{Dims, WeightDtype};
use crate::mel::MelError;
use crate::mel::device::DeviceMel;
use crate::observe::{Direction, Memory, ModelObserver, NoObserver, TransferKind};
use crate::tune::{Origin, TuneError, TuneKey, TuneTable};
use crate::weights::ModelWeights;

/// A model's weights on a runtime's GPU, the plans of its products and the kernels the encoder
/// and the decoder both launch (layer norms, bias fill, GELU).
#[derive(Debug)]
pub struct DeviceModel<'r> {
    pub(super) runtime: &'r WhisperRuntime,
    pub(super) weights: DeviceWeights,
    pub(super) plans: Arc<InvariantPlans>,
    pub(super) glue: EncoderGlue,
    pub(super) gelu: Gelu,
    /// The INT8 passes, on a model with INT8 weights.
    #[cfg(feature = "int8")]
    pub(super) q8: Option<crate::kernels::q8::Q8Glue>,
    pub(super) observer: Arc<dyn ModelObserver>,
    /// The form of each biased product key met so far ([`super::bias_form`]).
    pub(super) bias_forms: Mutex<HashMap<ProductKey, BiasForm>>,
}

/// How a [`DeviceModel`] is set up beyond its weights.
#[derive(Debug, Clone)]
pub struct ModelOptions {
    /// Where the model reports its copies.
    pub observer: Arc<dyn ModelObserver>,
    /// Persisted GEMM algorithms; `None` takes the heuristic's first and stores nothing.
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
        let rows = RowSets::bounded(&weights.manifest().dims);
        let plans = match &options.tune {
            None => InvariantPlans::new(rows, None, None),
            Some(tune) => {
                let key = TuneKey::for_gpu(gpu, weights.digest().to_owned())?;
                InvariantPlans::new(rows, Some(TuneTable::open(&tune.models, key)), tune.tuning)
            }
        };
        if weights.manifest().dtype == WeightDtype::I8 && !cfg!(feature = "int8") {
            return Err(DeviceError::Shape(
                "an INT8 export needs ot-whisper's `int8` feature (cudakit's INT8 operands)".into(),
            ));
        }
        if let Some(origin) = plans.origin() {
            options.observer.tune_file(&origin);
            match &origin {
                Origin::Stale(why) => tracing::warn!(
                    why,
                    "the tune file is not valid for this card, build or model: GEMM algorithms are chosen again and the file is replaced"
                ),
                origin => tracing::info!(?origin, "tune file"),
            }
        }
        let device_weights = DeviceWeights::upload(runtime.stream(), weights)?;
        options.observer.transfer(
            Direction::H2d,
            TransferKind::Weights,
            device_weights.bytes() as u64,
            // Once per load, from the mapped file: no staging is worth a second copy.
            Memory::Pageable,
        );
        #[cfg(feature = "int8")]
        let q8 = if device_weights.has_int8() {
            Some(crate::kernels::q8::Q8Glue::load(runtime)?)
        } else {
            None
        };
        let model = Self {
            weights: device_weights,
            plans: Arc::new(plans),
            glue: EncoderGlue::load(runtime)?,
            gelu: Gelu::load(runtime)?,
            #[cfg(feature = "int8")]
            q8,
            observer: options.observer,
            bias_forms: Mutex::default(),
            runtime,
        };
        runtime.stream().synchronize()?;
        Ok(model)
    }

    /// The device log-mel of this model's mel bin count, planning its product with the model's
    /// plans: the algorithm of the mel product is the model's one, persisted in its tune file, and
    /// a window's features come out the same from every log-mel built here.
    ///
    /// # Errors
    ///
    /// [`MelError`] when the `wmel` area is not built for this device or a library does not load.
    pub fn device_mel(&self) -> Result<DeviceMel, MelError> {
        DeviceMel::with_plans(
            self.runtime,
            self.dims().num_mel_bins,
            Arc::clone(&self.plans),
        )
    }

    /// The plan of a product at `site`, with the one algorithm its `super::invariant::ProductKey` runs everywhere.
    ///
    /// # Errors
    ///
    /// As [`InvariantPlans::plan`].
    pub fn product_plan(
        &self,
        site: Site,
        spec: Matmul,
    ) -> Result<Arc<MatmulPlan>, cudakit::Error> {
        self.plans.plan(self.runtime.gpu(), site, spec)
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
    pub(crate) fn gelu(&self) -> &Gelu {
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
