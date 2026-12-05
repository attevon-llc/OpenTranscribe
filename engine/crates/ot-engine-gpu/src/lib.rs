//! The GPU host layer of the engine: the VRAM ledger, NVML identity and sampling, and pinned
//! staging (L1-G2 part a, docs/design/v080_opt_wave1_plan.md section 10).
//!
//! Every call into NVML or the CUDA driver sits behind a trait ([`VramProbe`],
//! [`NvmlSource`], [`DeviceBackend`]), so the logic is unit-tested on fakes and no test
//! touches a real card unless it is an ignored "pending wave" test that reads its device
//! from the environment. Which card is used is decided by [`DeviceSelection::resolve`] from
//! config alone, before any driver call.

#![deny(unsafe_code)]

#[expect(
    unsafe_code,
    reason = "pinned allocation and asynchronous copies are driver FFI"
)]
mod cuda;
pub mod device;
mod error;
pub mod governor;
pub mod nvml;
pub mod select;
pub mod staging;

#[cfg(any(test, feature = "test-support"))]
pub mod fake;

pub use cuda::{CudaDevice, CudaPinned};
pub use device::{CopySpan, CopyToken, DeviceBackend, Direction};
pub use error::GpuError;
pub use governor::{
    Governor, Lease, LeaseInfo, LeaseKind, ModelId, Residency, StaticLedger, VramBudget, VramError,
    VramProbe, VramSnapshot,
};
pub use nvml::{GpuIdentity, GpuMetricsSink, GpuSample, NvmlLib, NvmlSampler, NvmlSource};
pub use select::{DeviceSelection, SelectedDevice, VisibleDevices};
pub use staging::{Download, Mode, PinnedBlock, PinnedPool, TransferSink, Upload};
