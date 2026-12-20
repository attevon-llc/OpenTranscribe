//! Paper benchmark leg U: speakrs diarization. The pure helpers (schemas, CLI enums)
//! build and test on any host; everything that touches speakrs sits behind the `cuda-rtx30` or
//! `cuda` feature and is exercised on the GPU host, never in a lane.

pub mod cli;
pub mod diarize;
#[cfg(feature = "gpu")]
pub mod engine;
pub mod hyp;
