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
mod parakeet;
mod protocol;
mod redecode;
mod ring;
mod sink;
mod slots;
mod speech;
mod whisper;
mod ws;
