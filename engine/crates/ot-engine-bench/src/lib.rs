//! The live load harness (`docs/design/v080_opt_wave4_plan.md` section 6).
//!
//! A paced stream simulator for `/v1/live` (protocol v1, plan section 3.4), whose log is scored by
//! `scripts/score_live_latency.py`, and a scripted fake server that speaks the same protocol, so
//! the harness, the scorer and the frontend can be exercised without a GPU.
//!
//! - [`schedule`]: which audio each simulated session plays, deterministic for a seed.
//! - [`pacer`]: the real-time frame clock; absolute deadlines, so a late frame never shifts the
//!   next one.
//! - [`protocol`]: the client side of the wire format (`start`, `clock`, the 20-byte audio header).
//! - [`client`]: one simulated stream, end to end.
//! - [`mint`]: the session token, from a local test key or from the application's API.
//! - [`report`]: the `ot-live-run/v1` log the scorer reads.
//! - [`tune`]: the profile tuner (`ot-engine-bench tune`).
//! - [`fake_engine`]: the scripted server.
//!
//! The wire types here are written from the plan's section 3.4 until `ot-engine-live` merges,
//! and are then replaced by its `protocol` module (a drift test against `live.schema.json` takes
//! over; see the lane report).

pub mod client;
pub mod fake_engine;
pub mod mint;
pub mod pacer;
pub mod protocol;
pub mod report;
pub mod schedule;
pub mod tune;
