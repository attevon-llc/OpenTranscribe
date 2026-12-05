//! Shared building blocks of the ASR-side spikes (`S2`, `S3`, `S6`, `S6b`, `S7`, `S8`, `S9`,
//! `S12`, `S13`, `S14`). Everything here is pure or CPU-only, so it is unit-tested in the lane;
//! the bins in `spike-asr` and `spike-demux` are thin shells that run the models on the GPU in M0.

pub mod audio;
pub mod batching;
pub mod budget;
pub mod contention;
pub mod endpoint;
pub mod gpu_guard;
pub mod hyp;
pub mod lid;
pub mod local_agreement;
pub mod mel;
pub mod poisson;
pub mod redecode;
pub mod result;
pub mod run;
pub mod stats;
pub mod sysinfo;
pub mod vram;
pub mod words;
