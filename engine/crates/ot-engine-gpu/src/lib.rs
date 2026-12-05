//! The GPU host layer of the engine: the VRAM ledger, NVML identity and sampling, and pinned
//! staging (L1-G2 part a, docs/design/v080_opt_wave1_plan.md section 10).
//!
//! Every call into NVML or the CUDA driver sits behind a trait ([`VramProbe`], [`NvmlSource`]), so the
//! logic is unit-tested on fakes and no test touches a real card unless it is an ignored
//! "pending wave" test that reads its device from the environment.

#![deny(unsafe_code)]

mod error;
pub mod governor;
pub mod nvml;
pub mod select;

#[cfg(any(test, feature = "test-support"))]
pub mod fake;

pub use error::GpuError;
pub use governor::{
    Governor, Lease, LeaseInfo, LeaseKind, ModelId, Residency, StaticLedger, VramBudget, VramError,
    VramProbe, VramSnapshot,
};
pub use nvml::{GpuIdentity, GpuMetricsSink, GpuSample, NvmlLib, NvmlSampler, NvmlSource};
pub use select::{DeviceSelection, SelectedDevice, VisibleDevices};
