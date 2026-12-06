//! Presidio-compatible PII pattern recognizers on the CPU (`ot-pii`, v0.8.0 lane RF-P1).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` §3.1 row 9 and §11.6. This crate
//! reproduces what v0.7.0's Presidio 2.2.366 analyzer (`pii_presidio._build_analyzer`) returns
//! for the entities the app keeps, before `_spans_from_raw` filters them.

#![forbid(unsafe_code)]

/// Everything that can fail while loading the data or analysing a text.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A bundled data file did not decode or has an unexpected shape.
    #[error("data file {file}: {detail}")]
    Data {
        /// The file under `data/`.
        file: &'static str,
        /// What is wrong.
        detail: String,
    },
}
