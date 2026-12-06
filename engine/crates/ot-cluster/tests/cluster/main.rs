//! Integration tests of `ot-cluster`: one binary so the helpers are shared.

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

mod bank_parity;
mod common;
mod golden;
mod pipeline;
