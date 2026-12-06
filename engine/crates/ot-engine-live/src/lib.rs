//! Live sessions on the engine (Wave 4 plan, `docs/design/v080_opt_wave4_plan.md` §3–§4).
//!
//! The browser streams PCM straight to the engine over `/v1/live` with a short-lived token the
//! API minted (D7, D10). This crate owns:
//!
//! - [`protocol`]: the wire types, the source of `live.schema.json`;
//! - [`auth`]: the Ed25519 live token check and the single-use `jti` store.

#![forbid(unsafe_code)]

pub mod auth;
pub mod protocol;
