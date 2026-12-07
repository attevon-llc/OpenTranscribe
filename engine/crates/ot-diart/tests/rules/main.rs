//! Hand-computed rules of the diart port: each test states the numbers it expects from the
//! reference's algorithm worked out on paper (the parity test, `../parity.rs`, checks the same
//! rules against goldens the reference code writes).

#![expect(
    clippy::unwrap_used,
    reason = "test code: a failed unwrap or panic is a failed test"
)]

mod aggregate;
mod cluster;
mod labels;
mod online;
