//! Sources, range cache, decoder supervision, sandbox, PcmSpool and waveform peaks.
//!
//! Owned by L1-D (the v0.8.0 engine foundation design notes section 6). Media comes in through a
//! [`source::MediaSource`], is decoded audio-only in a child process, and lands once on the host
//! in a file-backed PCM spool.

// Nothing here needs `unsafe` except the memory map of a finished spool (`spool::map`), which
// opts in with `#[expect(unsafe_code, reason = "...")]` and keeps its one block behind a safe API.
#![deny(unsafe_code)]

pub mod child;
pub mod decoder;
pub mod engine_metrics;
pub mod errors;
pub mod ffmpeg;
pub mod ingest;
pub mod metrics;
pub mod sandbox;
pub mod source;
pub mod spool;
pub mod ssrf;
pub mod stage;
pub mod wav;
pub mod waveform;
