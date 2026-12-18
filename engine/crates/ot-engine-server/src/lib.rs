//! The engine server: tonic services, axum routes, the internal secret, health, drain, and the
//! wiring of the core to the contract. The `ot-engine` binary is a thin CLI
//! over this library, so the in-process gRPC tests drive exactly what ships.

#![forbid(unsafe_code)]

pub mod align;
pub mod align_span;
pub mod asr;
pub mod card_rules;
pub mod catalog;
pub mod cpu;
pub mod decode_settings;
pub mod diar;
pub mod gpu_glue;
pub mod grpc;
pub mod healthcheck;
pub mod http;
pub mod image_tiers;
pub mod ingest;
pub mod jobs;
mod live;
pub mod live_asr;
mod live_cap;
pub mod live_capacity;
mod live_diar;
pub mod live_stream;
mod live_voiceprint;
mod live_voiceprint_device;
pub mod logging;
pub mod media;
pub mod mirror;
pub mod models;
pub mod oip;
pub mod parakeet;
pub mod playback;
pub mod playback_gpu;
pub mod playback_metrics;
pub mod provenance;
pub mod registry_record;
pub mod role_health;
pub mod routes;
pub mod secret;
pub mod selftest;
pub mod serve;
pub mod settings;
pub mod speakers;
pub mod state;
pub mod text;
pub mod trace_context;
pub mod vram_table;
