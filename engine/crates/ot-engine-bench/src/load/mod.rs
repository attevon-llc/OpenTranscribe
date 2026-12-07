//! The load generator (`ot-engine-bench load`): plays a [`mix::LoadMix`] against a running engine
//! and writes a latency report.
//!
//! - [`mix`]: the `ot-load-mix/v1` file.
//! - [`corpus`]: the recordings a mix draws from (parity manifests, `sha256sum` lists).
//! - [`arrivals`]: the seeded order of recordings and the Poisson arrival times.
//! - [`lag`]: event lag of the live streams, a sink on `ot-live-sim`'s log lines.
//! - [`hist`]: the latency histograms (HdrHistogram).

pub mod arrivals;
pub mod corpus;
pub mod hist;
pub mod lag;
pub mod mix;
