//! The live crate's tests (Wave 4 plan §4.4), one binary sharing `common`.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    reason = "test helpers outside #[test] functions: a failure there is a failed test"
)]

mod agreement;
mod agreement_prop;
mod auth;
mod common;
mod deadline;
mod diar_online;
mod parakeet;
mod protocol;
mod redecode;
mod ring;
mod sink;
mod slots;
mod speech;
mod streaming;
mod voiceprint_common;
mod voiceprint_index;
mod voiceprint_matcher;
mod voiceprint_session;
mod voiceprint_store;
mod voiceprint_sync;
mod whisper;
mod ws;
mod ws_diar;
mod ws_identity;
mod ws_refused;
mod ws_revoke;
