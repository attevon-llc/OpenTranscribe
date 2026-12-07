//! Where an encoder runs: the host CPU (FP32 on the native CPU backend, RF-E6) or one card (FP16
//! on the engine's kernels;
//! GLiNER's span model in the FP32 mode by default, [`GLINER_PRECISION`]).
//!
//! A [`Placement`] opens a model's exported weights into an [`EncoderBackend`]. The CUDA one
//! holds the card's one [`EncoderDevice`] (kernels, product plans and the shared activation
//! arena, opened on the first load) and the arena's lease: plan section 6 sizes one arena for
//! the largest pass of every encoder on the card and has the governor lease it **once**. Every
//! registered model reports its need before anything loads ([`Placement::plan`]), so the arena
//! is allocated at its final size on the first load and never regrows (a regrown arena drops
//! every captured graph).

use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use ot_encoder::cpu::Cpu;
use ot_encoder::device::{CudaEncoder, CudaSpan, EncoderDevice, Launch};
use ot_encoder::export::Exported;
use ot_encoder::manifest::{Manifest, WeightDtype};
use ot_encoder::program::{ArenaSizes, Precision};
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::reference::gliner::HostSpan;
use ot_encoder::span::SpanBackend;
use ot_encoder::{EncoderBackend, EncoderError};
use ot_engine_gpu::{Governor, Lease, ModelId};

/// The governor's name for the shared encoder arena's lease.
pub const ARENA_MODEL: &str = "encoder-arena";

/// The precision GLiNER's DeBERTa backbone runs in on a card: FP32, which keeps every span
/// probability of the five parity sets within the plan's 2e-3 of gliner's FP32 model (lane
/// RF-E4); at FP16 a few spans in ten thousand miss it.
pub const GLINER_PRECISION: Precision = Precision::Fp32;

/// Where a model's forward pass runs.
pub trait Placement: Send + Sync + 'static {
    /// The weight type the export rounds to.
    fn dtype(&self) -> WeightDtype;

    /// Records a registered model's arena need, before any model loads.
    fn plan(&self, arena: ArenaSizes);

    /// Device bytes the next [`Placement::open`] leases before the model can run, beyond its
    /// weights: the shared arena on the card's first load, 0 once it is held (and on the host).
    /// The registry makes room for them before it loads ([`ot_engine_gpu::ModelLoader::load_bytes`]).
    fn load_bytes(&self) -> u64 {
        0
    }

    /// Opens `src` (blocking: uploads its weights).
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the model does not fit the backend, the arena lease is refused
    /// (`Device` with "out of memory") or the device fails.
    fn open(&self, src: &Exported) -> Result<Box<dyn EncoderBackend>, EncoderError>;

    /// The precision a span model's backbone runs in here (what its leases are sized for).
    fn span_precision(&self) -> Precision {
        Precision::Fp32
    }

    /// Opens the span model `src` (exported in FP32; a backend that runs FP16 rounds at upload).
    ///
    /// # Errors
    ///
    /// As [`Placement::open`].
    fn open_span(&self, src: &Exported) -> Result<Box<dyn SpanBackend>, EncoderError>;

    /// Device bytes a span model's head may hold beside the shared arena for its largest pass
    /// (0 on the host, where it is RAM).
    fn span_workspace(&self, _manifest: &Manifest) -> u64 {
        0
    }

    /// Called after every forward pass: the CUDA placement writes the product algorithms the
    /// pass planned, if any are new (persisted tuning per device).
    fn after_pass(&self) {}
}

/// The host CPU: the native CPU backend (`ot_encoder::cpu`, owner answer FD-3), FP32 weights, one
/// thread pool shared by every model it opens. The lite image and every host without a card run
/// on it.
#[derive(Debug, Clone)]
pub struct CpuPlacement {
    cpu: Cpu,
}

impl CpuPlacement {
    /// A placement over `cpu`, whose pool the `[cpu]` budget sized.
    #[must_use]
    pub fn new(cpu: Cpu) -> Self {
        Self { cpu }
    }

    /// A placement over a new pool of `threads` threads.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the pool cannot start.
    pub fn with_threads(threads: usize) -> Result<Self, EncoderError> {
        Ok(Self::new(Cpu::with_threads(threads)?))
    }
}

impl Placement for CpuPlacement {
    fn dtype(&self) -> WeightDtype {
        WeightDtype::F32
    }

    fn plan(&self, _arena: ArenaSizes) {}

    fn open(&self, src: &Exported) -> Result<Box<dyn EncoderBackend>, EncoderError> {
        Ok(Box::new(self.cpu.encoder(src)?))
    }

    fn open_span(&self, src: &Exported) -> Result<Box<dyn SpanBackend>, EncoderError> {
        Ok(Box::new(self.cpu.span(src)?))
    }
}

/// The exact host reference (`ot_encoder::reference`, `f64` accumulation): the oracle the
/// service-level tests compare the service's output with bit for bit. Deployments run
/// [`CpuPlacement`].
#[derive(Debug, Clone, Copy, Default)]
pub struct HostPlacement;

impl Placement for HostPlacement {
    fn dtype(&self) -> WeightDtype {
        WeightDtype::F32
    }

    fn plan(&self, _arena: ArenaSizes) {}

    fn open(&self, src: &Exported) -> Result<Box<dyn EncoderBackend>, EncoderError> {
        Ok(Box::new(HostEncoder::new(src)?))
    }

    fn open_span(&self, src: &Exported) -> Result<Box<dyn SpanBackend>, EncoderError> {
        Ok(Box::new(HostSpan::new(src)?))
    }
}

struct CudaState {
    need: ArenaSizes,
    device: Option<Arc<EncoderDevice>>,
    arena: Option<Lease>,
}

/// One card, the process's visible ordinal `ordinal`.
pub struct CudaPlacement {
    ordinal: usize,
    governor: Arc<dyn Governor>,
    tune_dir: Option<PathBuf>,
    state: Mutex<CudaState>,
}

impl std::fmt::Debug for CudaPlacement {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CudaPlacement")
            .field("ordinal", &self.ordinal)
            .finish_non_exhaustive()
    }
}

fn refused(e: impl std::fmt::Display) -> EncoderError {
    EncoderError::Device(format!("out of memory: the encoder arena lease: {e}"))
}

impl CudaPlacement {
    /// The card at visible `ordinal`, leasing its arena from `governor`. With `tune_dir`, the
    /// device's product algorithms persist there per device and library version.
    #[must_use]
    pub fn new(ordinal: usize, governor: Arc<dyn Governor>, tune_dir: Option<PathBuf>) -> Self {
        Self {
            ordinal,
            governor,
            tune_dir,
            state: Mutex::new(CudaState {
                need: ArenaSizes::default(),
                device: None,
                arena: None,
            }),
        }
    }

    fn lock(&self) -> MutexGuard<'_, CudaState> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Bytes of the arena lease, 0 before the first load.
    #[must_use]
    pub fn arena_bytes(&self) -> u64 {
        self.lock().arena.as_ref().map_or(0, Lease::bytes)
    }

    /// The device, opened with the arena leased and allocated at the planned size.
    fn device(&self) -> Result<Arc<EncoderDevice>, EncoderError> {
        let mut st = self.lock();
        if let Some(d) = &st.device
            && st.arena.is_some()
        {
            return Ok(Arc::clone(d));
        }
        let bytes = st.need.bytes() as u64;
        // Fixed: every encoder on the card runs in it, so no eviction of one model frees it.
        let lease = self
            .governor
            .lease_fixed(&ModelId::new(ARENA_MODEL), bytes)
            .map_err(refused)?;
        let device = match &st.device {
            Some(d) => Arc::clone(d),
            None => EncoderDevice::open_tuned(self.ordinal, self.tune_dir.as_deref())?,
        };
        device.reserve(st.need)?;
        st.device = Some(Arc::clone(&device));
        st.arena = Some(lease);
        Ok(device)
    }
}

impl Placement for CudaPlacement {
    fn dtype(&self) -> WeightDtype {
        WeightDtype::F16
    }

    fn plan(&self, arena: ArenaSizes) {
        let mut st = self.lock();
        st.need = st.need.max(arena);
    }

    fn load_bytes(&self) -> u64 {
        let st = self.lock();
        if st.arena.is_some() {
            0
        } else {
            st.need.bytes() as u64
        }
    }

    fn open(&self, src: &Exported) -> Result<Box<dyn EncoderBackend>, EncoderError> {
        let device = self.device()?;
        Ok(Box::new(CudaEncoder::new(device, src, Launch::Graphs)?))
    }

    fn span_precision(&self) -> Precision {
        GLINER_PRECISION
    }

    fn open_span(&self, src: &Exported) -> Result<Box<dyn SpanBackend>, EncoderError> {
        let device = self.device()?;
        Ok(Box::new(CudaSpan::with_precision(
            device,
            src,
            Launch::Graphs,
            GLINER_PRECISION,
        )?))
    }

    fn span_workspace(&self, manifest: &Manifest) -> u64 {
        CudaSpan::scratch_bound(manifest) as u64
    }

    fn after_pass(&self) {
        let device = self.lock().device.clone();
        if let Some(device) = device
            && let Err(e) = device.save_tuning()
        {
            tracing::warn!(error = %e, "the encoder tune file could not be written");
        }
    }
}
