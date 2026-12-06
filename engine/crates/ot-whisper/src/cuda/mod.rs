//! The Whisper model on CUDA: the kernels of [`crate::kernels`] and cuBLASLt products assembled
//! into a running encoder and a decode lane (WN plan sections 5.6 and 5.7).
//!
//! - [`weights`]: every tensor of an exported model as FP16 on the device, uploaded once.
//! - [`model`]: [`model::DeviceModel`], the weights, the product plans and the kernels the
//!   encoder and the decoder share.
//! - [`tune`]: the model's product plans with persisted algorithms (WN-9).
//! - [`gemm`]: the linear layers as cuBLASLt `MatmulPlan`s through one `MatmulCache`.
//! - [`input`]: the device front end: device PCM gathered per window and its log-mel (D16).
//! - [`footprint`]: the device bytes of a lane by part, what it leases before it allocates.
//! - [`encoder`]: the encoder pass over a batch of windows and the cross K/V slots it fills.
//! - [`state`]: the lane's device state of plan section 5.0 and the copies of a check.
//! - [`decoder`]: one decode step over a span of groups, decoder then search.
//! - [`lane`]: [`CudaLane`], the [`crate::lane::LaneDevice`] on CUDA, with a step graph per span.
//! - [`align`]: the alignment replay's capture buffers and their post-processing (LN-C4).
//!
//! The layout follows scriptrs' `src/cuda/` (`fdc42fd`): one module per piece of device work, the
//! launchers' checks before every launch, and graph captures confined to the lane.

pub mod align;
pub mod decoder;
pub mod encoder;
pub mod footprint;
pub mod gemm;
#[expect(
    unsafe_code,
    reason = "device s16 PCM bytes viewed as samples; its SAFETY note states the alignment"
)]
pub mod input;
#[expect(
    unsafe_code,
    reason = "the step graphs' capture; its SAFETY note states the buffer contract"
)]
pub mod lane;
pub mod model;
pub mod state;
pub mod tune;
pub mod weights;

pub use lane::{CudaLane, StepLaunch};
pub use model::DeviceModel;

use thiserror::Error;

use crate::lane::LaneError;
use crate::weights::WeightsError;

/// A device operation that failed.
#[derive(Debug, Error)]
pub enum DeviceError {
    /// cudakit refused a call or the driver failed in it.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
    /// A driver call outside cudakit's wrappers failed.
    #[error(transparent)]
    Driver(#[from] cudakit::cudarc::driver::DriverError),
    /// The weights could not be read.
    #[error(transparent)]
    Weights(#[from] WeightsError),
    /// An input or a model does not fit what the device code was built for.
    #[error("{0}")]
    Shape(String),
}

impl DeviceError {
    /// Whether the driver ran out of device memory (`CUDA_ERROR_OUT_OF_MEMORY`), the one
    /// failure a smaller lane can avoid.
    #[must_use]
    pub fn is_out_of_memory(&self) -> bool {
        use cudakit::cudarc::driver::DriverError;
        use cudakit::cudarc::driver::sys::CUresult;
        let oom = |e: &DriverError| e.0 == CUresult::CUDA_ERROR_OUT_OF_MEMORY;
        match self {
            Self::Driver(e) | Self::Cuda(cudakit::Error::Driver(e)) => oom(e),
            _ => false,
        }
    }
}

impl From<DeviceError> for LaneError {
    fn from(error: DeviceError) -> Self {
        Self::Device(error.to_string())
    }
}
