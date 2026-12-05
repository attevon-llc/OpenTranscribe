//! Helpers shared by the ASR spike binaries.

pub mod inputs;
#[cfg(feature = "cuda")]
pub mod parakeet;
#[cfg(feature = "cuda")]
pub mod parakeet_modes;
