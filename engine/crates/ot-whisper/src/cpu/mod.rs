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
//! - `packed`: the decoder step's weights, packed once at load.
//!
//! Every product goes through `ot_cpu`: the encoder's on `matrixmultiply`'s sgemm, the decoder
//! step's on weights packed at load (rten-gemm, the same bits on x86-64 FMA), and every parallel
//! pass runs on one [`Compute`] pool, so a model shares the
//! `[cpu]` budget's threads with whatever else is given the same pool. A row's result does not
//! depend on the other rows of its product or on how the pool splits them (`ot_cpu::gemm`), which
//! is what lets a window decode to the same bits solo and in a batch.

mod attention;
mod encoder;
mod ops;
mod packed;
mod stepper;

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

/// The model on the CPU: the reference's weights, the decoder's packed for the step, and the
/// pool its passes run on.
#[derive(Debug)]
pub struct CpuModel {
    model: HostModel,
    decoder: packed::Decoder,
    compute: Arc<Compute>,
}

impl CpuModel {
    /// The model `model` on `compute`'s pool: the engine's one CPU pool, which the server builds
    /// from the `[cpu]` budget and hands to every CPU model. The decoder's step weights are
    /// packed here, once.
    ///
    /// # Errors
    ///
    /// [`ModelError::Shape`] when a decoder weight does not fit the model's dimensions.
    pub fn new(mut model: HostModel, compute: Arc<Compute>) -> Result<Self, ModelError> {
        let decoder = packed::Decoder::take(&mut model, &compute)?;
        Ok(Self {
            model,
            decoder,
            compute,
        })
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
