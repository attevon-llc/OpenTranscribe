//! Diarization-side measurement spikes. The pure helpers (schemas, window lists, statistics)
//! build and test on any host; everything that touches speakrs sits behind the `cuda-rtx30` or
//! `cuda` feature and is exercised on the GPU host, never in a lane.

pub mod batching;
pub mod calib;
pub mod cli;
pub mod diarize;
pub mod drift;
#[cfg(feature = "gpu")]
pub mod embed;
#[cfg(feature = "gpu")]
pub mod engine;
pub mod hyp;
pub mod migration;
#[cfg(feature = "gpu")]
pub mod sweep;
pub mod tile;
pub mod windows;
