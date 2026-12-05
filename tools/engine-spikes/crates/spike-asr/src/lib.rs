//! Helpers shared by the ASR spike binaries.

pub mod inputs;
#[cfg(feature = "cuda")]
pub mod parakeet;
#[cfg(feature = "cuda")]
pub mod parakeet_modes;
pub mod sysinfo;
#[cfg(feature = "ct2")]
pub mod whisper_ct2;
#[cfg(feature = "ct2")]
pub mod whisper_lid;
