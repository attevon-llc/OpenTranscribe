//! The diarization wiring end to end on the scripted backend: the v0.7.0 sidecar-compatible routes,
//! the `Embed` service, the diarization-only job and (with `native-whisper`) the transcription
//! job on the native Whisper host lane, over real HTTP and gRPC on loopback. No GPU.

mod asr;
mod audio;
mod client;
mod cluster;
#[path = "../common/mod.rs"]
mod common;
mod compat;
mod embed;
mod gender_model;
mod harness;
mod job;
