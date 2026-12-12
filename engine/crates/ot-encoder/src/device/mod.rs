//! The encoders on CUDA: the `nn` and Whisper kernels and cuBLASLt
//! products assembled into an [`EncoderBackend`](crate::EncoderBackend).
//!
//! - [`EncoderDevice`]: one GPU's runtime, the loaded kernels, the product plans and the shared
//!   activation arena ([`crate::arena`]), behind an `Arc` that every model on that GPU holds.
//! - [`weights`]: a model's tensors on the device, FP16 except the few the heads keep in FP32
//!   (every tensor in the FP32 mode, [`crate::program::Precision::Fp32`]).
//! - [`exec`]: the [`Executor`](crate::program::Executor) that launches a program's operations
//!   and records each pass shape as one CUDA graph; `exec32` holds its FP32-mode operations.
//! - [`backend`]: [`CudaEncoder`], the backend `ot-engine-text` holds per loaded model.
//! - [`span`]: [`CudaSpan`], GLiNER's span model: a [`CudaEncoder`] backbone and the span head
//!   on its last hidden state.
//!
//! The layout follows `ot-whisper`'s `cuda/` (`DeviceModel`, `DeviceEncoder`, the lane's graph
//! capture), with the model's pass written once as a [`Program`](crate::program::Program).

pub mod backend;
#[expect(
    unsafe_code,
    reason = "the pass graphs' capture; its SAFETY note states the buffer contract"
)]
pub mod exec;
mod exec32;
pub mod span;
pub mod weights;

use std::path::Path;
use std::sync::{Arc, Mutex};

use cudakit::cudarc::driver::{CudaView, CudaViewMut};
use cudakit::{Gpu, Library, Matmul, MatmulPlan, Options, Scale};
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::attn::LenFlashAttention;
use ot_nn::kernels::deberta::DebertaUnfused;
use ot_nn::kernels::embed::EmbedNorm;
use ot_nn::kernels::fp32::Fp32Glue;
use ot_nn::kernels::head::HeadKernels;
use ot_nn::kernels::pool::PoolKernels;
use ot_whisper::cuda::gemm::with_bias;
use ot_whisper::cuda::tune::TunedPlans;
use ot_whisper::kernels::enc::{EncoderGlue, Gelu};
use ot_whisper::tune::{TuneKey, TuneTable};

pub use backend::CudaEncoder;
pub use exec::Launch;
pub use span::CudaSpan;

use crate::arena::DeviceArena;
use crate::error::EncoderError;
use crate::program::ArenaSizes;

/// The `model` of the encoders' tune key: one table for every encoder on a card.
const TUNE_MODEL: &str = "ot-encoder";

/// Warps per block of the length-masked attention (`ot-whisper`'s encoder uses 4).
const ATTN_WARPS: usize = 4;

/// A device failure as the backend's error.
pub(crate) fn device_error(e: impl std::fmt::Display) -> EncoderError {
    EncoderError::Device(e.to_string())
}

/// The operands of [`addmm_f16`]: `x`, the weight and the optional bias.
pub(crate) type F16Operands<'v, 'a> = (
    &'v CudaView<'a, u16>,
    &'v CudaView<'a, u16>,
    Option<&'v CudaView<'a, u16>>,
);

/// `y = round(x · wᵀ + b)` in FP16: `spec` (rows, widths, FP16 operands and output, and the
/// activation epilogue when the layer has one) with the bias in the cuBLASLt epilogue
/// ([`with_bias`]), or the product alone when there is no bias. `plan_for` resolves the plan of
/// a spec (the device's [`TunedPlans`], or a [`MatmulCache`]). The one copy of this rule for
/// every encoder device path (the BERT-family programs' `Op::Linear`, wav2vec2).
///
/// The bias add and the one FP16 rounding are those of the `addmm` form this replaced (the FP16
/// bias written into `y`, then β = 1); `ot_whisper::cuda::gemm` has the numerics note.
///
/// # Errors
///
/// [`EncoderError::Device`] when the plan or the product fails, [`EncoderError::Shape`] for an
/// epilogue with no bias form.
pub(crate) fn addmm_f16<P>(
    gpu: &Gpu,
    plan_for: P,
    spec: Matmul,
    (x, w, bias): F16Operands<'_, '_>,
    y: &mut CudaViewMut<'_, u16>,
) -> Result<(), EncoderError>
where
    P: FnOnce(&Gpu, Matmul) -> Result<Arc<MatmulPlan>, cudakit::Error>,
{
    match bias {
        Some(bias) => {
            let epilogue = with_bias(spec.epilogue).ok_or_else(|| {
                EncoderError::Shape(format!("no bias form of the {:?} epilogue", spec.epilogue))
            })?;
            let plan = plan_for(gpu, spec.with_epilogue(epilogue))?;
            gpu.matmul_bias(&plan, Scale::OVERWRITE, x, w, bias, y)?;
        }
        None => {
            let plan = plan_for(gpu, spec)?;
            gpu.matmul(&plan, Scale::OVERWRITE, x, w, y)?;
        }
    }
    Ok(())
}

/// Every kernel a token-family pass launches.
#[derive(Debug)]
pub struct Kernels {
    pub(crate) glue: EncoderGlue,
    pub(crate) gelu: Gelu,
    pub(crate) embed: EmbedNorm,
    pub(crate) attn: LenFlashAttention,
    pub(crate) pool: PoolKernels,
    pub(crate) head: HeadKernels,
    /// DeBERTa-v2's unfused disentangled attention (its own GEMM plans and `nattn_deberta_rel`).
    pub(crate) deberta: DebertaUnfused,
    /// The FP32 mode's residual + layer norm and GELU (`nf32`).
    pub(crate) fp32: Fp32Glue,
}

/// One GPU for the encoders: its runtime, kernels, product plans and the shared arena.
#[derive(Debug)]
pub struct EncoderDevice {
    pub(crate) runtime: NnRuntime,
    pub(crate) kernels: Kernels,
    pub(crate) plans: TunedPlans,
    pub(crate) arena: Mutex<DeviceArena>,
}

impl EncoderDevice {
    /// Opens visible device `ordinal`, loads the kernels and prepares cuBLASLt. The arena starts
    /// empty and grows as models load.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when the device, a kernel area (not built, or a device older
    /// than sm_80 for the attention) or the library cannot be loaded.
    pub fn open(ordinal: usize) -> Result<Arc<Self>, EncoderError> {
        Self::open_tuned(ordinal, None)
    }

    /// [`Self::open`], with the product algorithms persisted under the models volume `models`
    /// (`<models>/engine/tune/<device>-<cuBLASLt version>-ot-encoder.json`, `ot_whisper::tune`'s
    /// file): one table per card and library version for every encoder, since an algorithm
    /// belongs to a product shape, not to a model. A product the file lacks takes the
    /// heuristic's first algorithm and is recorded, so the next process runs the same bits.
    ///
    /// # Errors
    ///
    /// As [`Self::open`].
    pub fn open_tuned(ordinal: usize, models: Option<&Path>) -> Result<Arc<Self>, EncoderError> {
        let runtime = NnRuntime::open(ordinal, Options::default()).map_err(device_error)?;
        let gpu = runtime.gpu();
        gpu.prepare(Library::CublasLt).map_err(device_error)?;
        let plans = match models {
            None => TunedPlans::heuristic(),
            Some(models) => {
                let key = TuneKey {
                    device: gpu.context().name().map_err(device_error)?,
                    cublaslt_version: gpu.cublaslt_version().map_err(device_error)?,
                    model: TUNE_MODEL.to_owned(),
                };
                TunedPlans::persisted(TuneTable::open(models, key), None)
            }
        };
        let kernels = Kernels {
            glue: EncoderGlue::load(&runtime).map_err(device_error)?,
            gelu: Gelu::load(&runtime).map_err(device_error)?,
            embed: EmbedNorm::load(&runtime).map_err(device_error)?,
            attn: LenFlashAttention::load(&runtime, ATTN_WARPS).map_err(device_error)?,
            pool: PoolKernels::load(&runtime).map_err(device_error)?,
            head: HeadKernels::load(&runtime).map_err(device_error)?,
            deberta: DebertaUnfused::load(&runtime).map_err(device_error)?,
            fp32: Fp32Glue::load(&runtime).map_err(device_error)?,
        };
        let arena =
            DeviceArena::new(runtime.stream(), ArenaSizes::default()).map_err(device_error)?;
        Ok(Arc::new(Self {
            runtime,
            kernels,
            plans,
            arena: Mutex::new(arena),
        }))
    }

    /// Grows the shared arena to hold `need`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when the allocation fails or a pass panicked holding the arena.
    pub fn reserve(&self, need: ArenaSizes) -> Result<(), EncoderError> {
        let mut arena = self
            .arena
            .lock()
            .map_err(|_| EncoderError::Device("a pass panicked holding the arena".into()))?;
        arena
            .reserve(self.runtime.stream(), need)
            .map_err(device_error)?;
        Ok(())
    }

    /// Writes the tune file when a product was planned since the device opened (after a
    /// model's first passes); whether it wrote. A device opened without a models volume writes
    /// nothing.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when the file cannot be written.
    pub fn save_tuning(&self) -> Result<bool, EncoderError> {
        self.plans.save().map_err(device_error)
    }

    /// Bytes of the shared arena.
    ///
    /// # Errors
    ///
    /// As [`Self::reserve`].
    pub fn arena_bytes(&self) -> Result<usize, EncoderError> {
        Ok(self
            .arena
            .lock()
            .map_err(|_| EncoderError::Device("a pass panicked holding the arena".into()))?
            .bytes())
    }
}
