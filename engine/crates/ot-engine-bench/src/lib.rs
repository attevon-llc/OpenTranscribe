//! The live load harness (the v0.8.0 live transcription design notes section 6).
//!
//! A paced stream simulator for `/v1/live` (protocol v1, plan section 3.4), whose log is scored by
//! `scripts/score_live_latency.py`, and a scripted fake server that speaks the same protocol, so
//! the harness, the scorer and the frontend can be exercised without a GPU.
//!
//! - [`schedule`]: which audio each simulated session plays, deterministic for a seed.
//! - [`pacer`]: the real-time frame clock; absolute deadlines, so a late frame never shifts the
//!   next one.
//! - [`protocol`]: the client side of the wire format (`start`, `clock`, the 20-byte audio header).
//! - [`capacity`]: the live capacity search (`ot-engine-bench live-capacity`).
//! - [`cell`]: the tuner's cell runner (`ot-engine-bench cell`).
//! - [`client`]: one simulated stream, end to end.
//! - [`mint`]: the session token, from a local test key or from the application's API.
//! - [`mint_args`]: the flags that choose a token source, shared by the binaries.
//! - [`report`]: the `ot-live-run/v1` log the scorer reads.
//! - [`sim`]: plays a plan's sessions and hands every logged line to its sinks.
//! - [`load`]: the load generator (`ot-engine-bench load`).
//! - [`tune`]: the profile tuner (`ot-engine-bench tune`).
//! - [`fake_engine`]: the scripted live server; [`fake_batch`]: the fake batch engine of the cell
//!   runner's tests.
//!
//! The wire types here are written from the plan's section 3.4 until `ot-engine-live` merges,
//! and are then replaced by its `protocol` module (a drift test against `live.schema.json` takes
//! over; see the lane report).

pub mod capacity;
pub mod cell;
pub mod client;
pub mod fake_batch;
pub mod fake_engine;
pub mod load;
pub mod mint;
pub mod mint_args;
pub mod pacer;
pub mod protocol;
pub mod report;
pub mod schedule;
pub mod sim;
pub mod tune;
