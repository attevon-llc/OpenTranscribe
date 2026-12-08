//! The diarization wiring end to end on the scripted backend: the `Embed` service, the diarization-only job and (with `whisper-cpu`) the transcription
//! job on the native Whisper host lane, over real HTTP and gRPC on loopback. No GPU.

mod asr;
mod audio;
mod client;
mod cluster;
#[path = "../common/mod.rs"]
mod common;
mod embed;
mod gender_model;
mod harness;
mod job;
mod removed_routes;
