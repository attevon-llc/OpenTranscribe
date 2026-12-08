//! The tuner's cell runner (`ot-engine-bench cell`): one engine start, one load mix, one
//! `ot-tune-cell/v1` measurement.
//!
//! - [`detach`]: the engine file of a run with locally minted tokens.
//! - [`engine`]: the engine process (start, readiness, scrape, SIGTERM) and its log.
//! - [`prom`]: reading the engine's `/metrics`.
//! - [`vram`]: the card's memory peak.
//! - [`measure`]: scrapes, report and peak to the measurement document.
//! - [`cli`]: the subcommand.

pub mod cli;
pub mod detach;
pub mod engine;
pub mod measure;
pub mod prom;
pub mod vram;
