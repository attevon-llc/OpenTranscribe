//! The diarization wiring end to end on the scripted backend: the diar-native compatible routes,
//! the `Embed` service and the diarization-only job, over real HTTP and gRPC on loopback.
//! No model, no GPU.

mod audio;
mod client;
#[path = "../common/mod.rs"]
mod common;
mod compat;
mod embed;
mod gender_model;
mod harness;
mod job;
