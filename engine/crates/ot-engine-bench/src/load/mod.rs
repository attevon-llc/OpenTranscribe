//! The load generator (`ot-engine-bench load`): plays a [`mix::LoadMix`] against a running engine
//! and writes a latency report.
//!
//! - [`mix`]: the `ot-load-mix/v1` file.
//! - [`corpus`]: the recordings a mix draws from (parity manifests, `sha256sum` lists).
//! - [`arrivals`]: the seeded order of recordings and the Poisson arrival times.
//! - [`batch`]: the batch driver over a [`batch::BatchTarget`]; [`grpc`] is the real one.
//! - [`lag`]: event lag of the live streams, a sink on `ot-live-sim`'s log lines.
//! - [`hist`]: the latency histograms (HdrHistogram).
//! - [`run`]: one run of a mix, batch and live together; [`summary`] is its report.
//! - [`cli`]: the subcommand.

pub mod arrivals;
pub mod batch;
pub mod cli;
pub mod corpus;
pub mod grpc;
pub mod hist;
pub mod lag;
pub mod mix;
pub mod run;
pub mod summary;
