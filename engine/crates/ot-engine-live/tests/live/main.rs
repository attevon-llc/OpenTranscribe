//! The live crate's tests (Wave 4 plan §4.4), one binary sharing `common`.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] functions: a failure there is a failed test"
)]

mod auth;
mod common;
mod protocol;
