//! Shared plumbing for the engine measurement spikes (first phase of the v0.8.0 optimisation plan).
//!
//! Every spike binary writes one [`result::RunRecord`] JSON per run, refuses to start on a
//! forbidden card ([`gpu::GpuTarget`]), and samples VRAM through [`vram::VramSampler`] while it
//! works. Nothing here talks to an inference engine.

pub mod error;
pub mod gpu;
pub mod manifest;
pub mod result;
pub mod rttm;
pub mod stats;
pub mod vram;
pub mod wav;

pub use error::{Result, SpikeError};
