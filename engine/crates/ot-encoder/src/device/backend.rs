//! [`CudaEncoder`]: one model on an [`EncoderDevice`], the CUDA [`EncoderBackend`].
//!
//! A model holds its weights and its graphs; the arena, kernels and plans are the device's. A
//! pass locks the shared arena for its whole duration (one encoder pass at a time per GPU,
//! plan section 6), so models on one device serialise and never see each other's activations.
//! Lock order: the arena, then the model's programs, then its graphs.

use std::sync::{Arc, Mutex, MutexGuard};

use cudakit::Graph;

use super::EncoderDevice;
use super::exec::{Exec, Launch};
use super::weights::DeviceWeights;
use crate::backend::{EncoderBackend, Output};
use crate::batch::TokenBatch;
use crate::config::Family;
use crate::error::EncoderError;
use crate::families;
use crate::graph::GraphSlots;
use crate::heads::device::{DenseWeights, TailWeights, tail_weights};
use crate::manifest::Manifest;
use crate::program::Precision;
use crate::reference::Stages;
use crate::runner::{self, Programs};
use crate::weights::TensorSource;

/// One model on the GPU.
#[derive(Debug)]
pub struct CudaEncoder {
    // First, so the graphs drop before the weights their replays read.
    graphs: Mutex<GraphSlots<Graph>>,
    weights: DeviceWeights,
    device: Arc<EncoderDevice>,
    programs: Mutex<Programs>,
    tail: Vec<DenseWeights>,
    manifest: Manifest,
    launch: Launch,
    precision: Precision,
}

fn lock<T>(m: &Mutex<T>) -> Result<MutexGuard<'_, T>, EncoderError> {
    m.lock()
        .map_err(|_| EncoderError::Device("a previous pass panicked".into()))
}

impl CudaEncoder {
    /// Checks that the model fits the device kernels, grows the shared arena for its largest
    /// pass and uploads its weights.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] when the model does not fit the kernels
    /// ([`families::support`]); [`EncoderError::Weights`] or [`EncoderError::Device`] when a tensor
    /// cannot be read or uploaded.
    pub fn new(
        device: Arc<EncoderDevice>,
        src: &dyn TensorSource,
        launch: Launch,
    ) -> Result<Self, EncoderError> {
        Self::with_precision(device, src, launch, Precision::Fp16)
    }

    /// [`Self::new`] in `precision`. The FP32 mode covers DeBERTa-v2 (GLiNER's backbone).
    ///
    /// # Errors
    ///
    /// As [`Self::new`]; [`EncoderError::Unsupported`] for another family in
    /// [`Precision::Fp32`].
    pub fn with_precision(
        device: Arc<EncoderDevice>,
        src: &dyn TensorSource,
        launch: Launch,
        precision: Precision,
    ) -> Result<Self, EncoderError> {
        let manifest = src.manifest().clone();
        families::support(&manifest).map_err(EncoderError::Unsupported)?;
        if precision == Precision::Fp32 && manifest.family != Family::DebertaV2 {
            return Err(EncoderError::Unsupported(format!(
                "the FP32 mode runs DeBERTa-v2, not {:?}",
                manifest.family
            )));
        }
        let mut programs = Programs::at(&manifest, precision)?;
        device.reserve(programs.arena_sizes()?)?;
        let weights = DeviceWeights::upload(
            device.runtime.stream(),
            src,
            &programs.f32_weights()?,
            precision,
        )?;
        device.runtime.stream().synchronize()?;
        Ok(Self {
            graphs: Mutex::new(GraphSlots::default()),
            weights,
            device,
            programs: Mutex::new(programs),
            tail: tail_weights(src)?,
            manifest,
            launch,
            precision,
        })
    }

    /// The precision the model runs in.
    #[must_use]
    pub fn precision(&self) -> Precision {
        self.precision
    }

    /// Device bytes of the model's weights.
    #[must_use]
    pub fn weight_bytes(&self) -> usize {
        self.weights.bytes()
    }

    /// Graphs captured so far.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when a pass panicked holding them.
    pub fn graphs(&self) -> Result<usize, EncoderError> {
        Ok(lock(&self.graphs)?.len())
    }

    /// The output and the stages (`emb`, `layer<k>`) of a one-pass batch, eager.
    ///
    /// # Errors
    ///
    /// As [`runner::stages`].
    pub fn stages(&self, batch: &TokenBatch) -> Result<(Stages, Output), EncoderError> {
        self.with_exec(|exec, programs, tail| runner::stages(exec, programs, batch, tail))
    }

    /// Runs `f` with the device locked for one or more passes of this model.
    pub(crate) fn with_exec<T>(
        &self,
        f: impl FnOnce(&mut Exec<'_>, &mut Programs, &TailWeights) -> Result<T, EncoderError>,
    ) -> Result<T, EncoderError> {
        let mut arena = lock(&self.device.arena)?;
        let mut programs = lock(&self.programs)?;
        let mut graphs = lock(&self.graphs)?;
        let mut exec = Exec {
            device: &self.device,
            arena: &mut arena,
            weights: &self.weights,
            graphs: &mut graphs,
            launch: self.launch,
            precision: self.precision,
        };
        f(&mut exec, &mut programs, &self.tail)
    }
}

impl EncoderBackend for CudaEncoder {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &TokenBatch) -> Result<Output, EncoderError> {
        self.with_exec(|exec, programs, tail| runner::run(exec, programs, batch, tail))
    }
}
