//! `ot-engine-bench live-capacity`: the highest number of live sessions a card keeps within the
//! latency bounds, per live engine, measured on the card the command runs on.
//!
//! A profile's `live.max_streams` and `live.max_redecode_sessions` are capacities. A profile for
//! a card nobody measured can only carry a derivation, so the operator of any card runs this
//! command once and keeps what it writes (an operator file) instead of trusting a guess.
//!
//! - [`engine`]: the three live engines and the slot count each one is limited by.
//! - [`knee`]: the search for the highest session count that still meets the bounds.
//! - [`trial`]: one session count played against a batch background, and what judges it.
//! - [`report`]: the result document and the operator file.
//! - [`cli`]: the subcommand.

pub mod cli;
pub mod engine;
pub mod knee;
pub mod report;
pub mod trial;
