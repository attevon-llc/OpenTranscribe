//! The Whisper model on CUDA: the kernels of [`crate::kernels`] and cuBLASLt products assembled
//! into a running encoder and a decode lane.
//!
//! - [`weights`]: every tensor of an exported model as FP16 on the device, uploaded once.
//! - [`model`]: [`model::DeviceModel`], the weights, the product plans and the kernels the
//!   encoder and the decoder share.
//! - [`invariant`]: the model's product plans: one persisted cuBLASLt algorithm per product for
//!   every row count, so a result does not depend on its batch (contract BI-1).
//! - [`rows`]: the row counts each product site can present, which the algorithms are chosen over.
//! - [`tune`]: product plans with one algorithm per row count, for models that need not be batch
//!   invariant.
//! - [`gemm`]: the linear layers as cuBLASLt products, each at its [`rows::Site`].
//! - [`input`]: the device front end: device PCM gathered per window and its log-mel.
//! - [`footprint`]: the device bytes of a lane by part, what it leases before it allocates.
//! - [`encoder`]: the encoder pass over a batch of windows and the cross K/V slots it fills.
//! - [`unfused`]: the encoder attention as cuBLASLt products where the fused kernel does not run.
//! - [`state`]: the lane's device state and the copies of a check.
//! - [`record`]: the packed records a check and an admission copy in one piece.
//! - [`staging`]: the page-locked host buffers every hot-path copy goes through.
//! - [`decoder`]: one decode step over a span of groups, decoder then search.
//! - [`lane`]: [`CudaLane`], the [`crate::lane::LaneDevice`] on CUDA, with a step graph per span.
//! - [`align`]: the alignment capture buffers and their post-processing.
//! - [`pass`]: a decoded window's alignment as one pass of rows over the decoder (plan W1).
//!
//! The layout follows scriptrs' `src/cuda/` (`fdc42fd`): one module per piece of device work, the
//! launchers' checks before every launch, and graph captures confined to the lane.

pub mod align;
pub mod bias_form;
pub mod decoder;
pub mod encoder;
pub mod footprint;
pub mod gemm;
#[expect(
    unsafe_code,
    reason = "device s16 PCM bytes viewed as samples; its SAFETY note states the alignment"
)]
pub mod input;
pub mod invariant;
#[expect(
    unsafe_code,
    reason = "the step graphs' capture; its SAFETY note states the buffer contract"
)]
pub mod lane;
pub mod model;
pub mod pass;
pub mod record;
pub mod rows;
#[expect(
    unsafe_code,
    reason = "page-locked staging buffers and 32-bit views of the lane buffers; each SAFETY note \
              states the allocation and layout contract"
)]
pub mod staging;
pub mod state;
pub mod tune;
pub mod unfused;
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
    pub(crate) fn is_out_of_memory(&self) -> bool {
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
