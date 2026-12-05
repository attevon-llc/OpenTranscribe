//! Diarization-side measurement spikes. The pure helpers (schemas, window lists, statistics)
//! build and test on any host; everything that touches speakrs sits behind the `cuda-rtx30` or
//! `cuda` feature and is exercised on the GPU host, never in a lane.

pub mod cli;
pub mod diarize;
#[cfg(feature = "gpu")]
pub mod engine;
pub mod hyp;
