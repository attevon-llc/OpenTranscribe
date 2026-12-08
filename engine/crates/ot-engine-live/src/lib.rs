//! Live sessions on the engine (Wave 4 plan, the v0.8.0 live transcription design notes §3–§4).
//!
//! The browser streams PCM straight to the engine over `/v1/live` with a short-lived token the
//! API minted (D7, D10). This crate owns:
//!
//! - [`protocol`]: the wire types, the source of `live.schema.json`;
//! - [`auth`]: the Ed25519 live token check and the single-use `jti` store;
//! - [`slots`]: sequence slots, the one count of live capacity; a session that finds none is
//!   refused at once, never queued behind batch work;
//! - [`ring`], [`clock`], [`sink`]: the PCM ring, session time and the clock offset, and the
//!   bounded outbound event channel; [`segments`] (with `word_speakers`): the final segments,
//!   each word with its speaker by the batch assembly's overlap rule;
//! - [`diar`]: online diarization, diart's method on the speakrs models (L4-C);
//! - [`voiceprint`]: the host voiceprint index, its sync with the API and the live speaker
//!   matcher (L4-G1);
//! - `session` and [`ws`]: the session loop and the route;
//! - [`asr`] and [`parts`]: the seams the ASR, diarization, voiceprint and archive lanes plug
//!   into; [`control`]: the engine → Python calls; [`revoke`]: revocation of open sessions.
//!
//! Model work for live sessions is submitted as admission class `Live`, above every batch
//! class; it never runs on a tokio worker.

#![forbid(unsafe_code)]

pub mod asr;
pub mod auth;
pub mod clock;
pub mod control;
pub mod diar;
pub mod error;
pub mod parts;
pub mod persist;
pub mod protocol;
pub mod revoke;
pub mod ring;
pub mod segments;
pub mod service;
mod session;
pub mod sink;
pub mod slots;
#[cfg(feature = "test-support")]
pub mod testing;
pub mod voiceprint;
mod word_speakers;
pub mod ws;
