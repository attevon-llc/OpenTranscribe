//! The encoders on CUDA (plan section 7.3, RF-E2): the `nn` and Whisper kernels and cuBLASLt
//! products assembled into an [`EncoderBackend`](crate::EncoderBackend).
//!
//! - [`EncoderDevice`]: one GPU's runtime, the loaded kernels, the product plans and the shared
//!   activation arena ([`crate::arena`]), behind an `Arc` that every model on that GPU holds.
//! - [`weights`]: a model's tensors on the device, FP16 except the few the heads keep in FP32.
//! - [`exec`]: the [`Executor`](crate::program::Executor) that launches a program's operations
//!   and records each pass shape as one CUDA graph.
//! - [`backend`]: [`CudaEncoder`], the backend `ot-engine-text` holds per loaded model.
//!
//! The layout follows `ot-whisper`'s `cuda/` (`DeviceModel`, `DeviceEncoder`, the lane's graph
//! capture), with the model's pass written once as a [`Program`](crate::program::Program).

pub mod backend;
#[expect(
    unsafe_code,
    reason = "the pass graphs' capture; its SAFETY note states the buffer contract"
)]
pub mod exec;
pub mod weights;

use std::sync::{Arc, Mutex};

use cudakit::{Library, MatmulCache, Options};
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::attn::LenFlashAttention;
use ot_nn::kernels::embed::EmbedNorm;
use ot_nn::kernels::head::HeadKernels;
use ot_nn::kernels::pool::PoolKernels;
use ot_whisper::kernels::enc::{EncoderGlue, Gelu};

pub use backend::CudaEncoder;
pub use exec::Launch;

use crate::arena::DeviceArena;
use crate::error::EncoderError;
use crate::program::ArenaSizes;

/// Warps per block of the length-masked attention (`ot-whisper`'s encoder uses 4).
const ATTN_WARPS: usize = 4;

/// A device failure as the backend's error.
pub(crate) fn device_error(e: impl std::fmt::Display) -> EncoderError {
    EncoderError::Device(e.to_string())
}

/// Every kernel a BERT-family pass launches.
#[derive(Debug)]
pub struct Kernels {
    pub(crate) glue: EncoderGlue,
    pub(crate) gelu: Gelu,
    pub(crate) embed: EmbedNorm,
    pub(crate) attn: LenFlashAttention,
    pub(crate) pool: PoolKernels,
    pub(crate) head: HeadKernels,
}

/// One GPU for the encoders: its runtime, kernels, product plans and the shared arena.
#[derive(Debug)]
pub struct EncoderDevice {
    pub(crate) runtime: NnRuntime,
    pub(crate) kernels: Kernels,
    pub(crate) plans: MatmulCache,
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
        let runtime = NnRuntime::open(ordinal, Options::default()).map_err(device_error)?;
        runtime
            .gpu()
            .prepare(Library::CublasLt)
            .map_err(device_error)?;
        let kernels = Kernels {
            glue: EncoderGlue::load(&runtime).map_err(device_error)?,
            gelu: Gelu::load(&runtime).map_err(device_error)?,
            embed: EmbedNorm::load(&runtime).map_err(device_error)?,
            attn: LenFlashAttention::load(&runtime, ATTN_WARPS).map_err(device_error)?,
            pool: PoolKernels::load(&runtime).map_err(device_error)?,
            head: HeadKernels::load(&runtime).map_err(device_error)?,
        };
        let arena =
            DeviceArena::new(runtime.stream(), ArenaSizes::default()).map_err(device_error)?;
        Ok(Arc::new(Self {
            runtime,
            kernels,
            plans: MatmulCache::new(None),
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
