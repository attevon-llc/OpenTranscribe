//! The profile tuner (`ot-engine-bench tune`, plan section 3.11.4 and the wave 5 plan section 5).
//!
//! It searches the engine's batching knobs for the highest aggregate batch throughput that keeps
//! every live p95, the VRAM headroom and the no-OOM rule, and writes a proposed profile with a
//! report. It never edits a committed file and never drives an engine itself.
//!
//! - [`space`]: the knobs and their values, over the engine's typed config.
//! - [`measure`]: the `ot-tune-cell/v1` measurement and the evaluator contract.
//! - [`constraints`]: what a measurement must satisfy.
//! - [`cell`]: a candidate run more than once, cached by the config's sha256.
//! - [`search`]: coordinate descent with a noise gate, then confirmation at double length.
//! - [`outcome`], [`summary`]: what was found, and `tuning.json` / `tuning.md`.
//! - [`proposal`]: the proposed profile file.
//! - [`process`]: the evaluator that runs one cell-runner process per run.
//! - [`cli`]: the subcommand.

pub mod cell;
pub mod cli;
pub mod constraints;
pub mod measure;
pub mod outcome;
pub mod process;
pub mod proposal;
pub mod search;
pub mod space;
pub mod summary;

#[cfg(test)]
mod search_tests;
#[cfg(test)]
pub(crate) mod testing;
