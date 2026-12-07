//! The native CPU backend (lane CPU-W, `docs/design/v080_cpu_whisper_plan.md`): the reference
//! model's layer graph and weights ([`HostModel`]) with its products and threads on `ot-cpu`, for
//! CPU-only hosts and the lite image (owner ruling FD-3: no CTranslate2, no C++ ML runtime).
//!
//! It reuses, rather than copies, everything around the arithmetic: the weights are the
//! reference's `f32` tensors in the device layout, and decoding runs on the host decode lane
//! ([`crate::lane::host::HostLane`]) with its search, refill, alignment replay and capture.
//!
//! - `ops`: `f32` GELU and softmax, the reference's layer norm on row blocks of the pool.
//! - `attention`: per-head attention on `ot_cpu::gemm`'s two products.
//! - `encoder`: features to the encoder output and the cross K/V.
//! - [`CpuStepper`]: the decoder step for the host decode lane, the rows of a step batched.
//!
//! Every product is `matrixmultiply`'s sgemm through `ot_cpu` (one GEMM for every CPU model of
//! the engine), and every parallel pass runs on one [`Compute`] pool, so a model shares the
//! `[cpu]` budget's threads with whatever else is given the same pool. A row's result does not
//! depend on the other rows of its product or on how the pool splits them (`ot_cpu::gemm`), which
//! is what lets a window decode to the same bits solo and in a batch.

mod attention;
mod encoder;
mod ops;
mod stepper;

use std::num::NonZeroUsize;
use std::sync::Arc;

pub use ot_cpu::{Compute, CpuError};
pub use stepper::CpuStepper;

use crate::manifest::Dims;
use crate::reference::model::{HostModel, ModelError};

impl From<CpuError> for ModelError {
    fn from(e: CpuError) -> Self {
        Self::Shape(e.to_string())
    }
}

/// The model on the CPU: the reference's weights and the pool its passes run on.
#[derive(Debug)]
pub struct CpuModel {
    model: HostModel,
    compute: Arc<Compute>,
}

impl CpuModel {
    /// The model `model` on `compute`'s pool.
    #[must_use]
    pub fn new(model: HostModel, compute: Arc<Compute>) -> Self {
        Self { model, compute }
    }

    /// The model `model` on a new pool of `threads` threads (`ot-cpu-<i>`).
    ///
    /// # Errors
    ///
    /// [`CpuError::Pool`] when the threads cannot be started.
    pub fn with_threads(model: HostModel, threads: NonZeroUsize) -> Result<Self, CpuError> {
        Ok(Self::new(model, Arc::new(Compute::new(threads.get())?)))
    }

    /// The model's dimensions.
    #[must_use]
    pub fn dims(&self) -> &Dims {
        self.model.dims()
    }

    /// Threads of the pool.
    #[must_use]
    pub fn threads(&self) -> usize {
        self.compute.threads()
    }
}
