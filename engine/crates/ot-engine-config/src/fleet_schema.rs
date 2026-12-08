//! The `[fleet]` table: how this engine advertises itself to the API and the workers when one
//! deployment runs several engines (one per card, or one per host). Same rules as the rest of the
//! schema: unknown keys are rejected and there are no serde defaults.

use serde::{Deserialize, Serialize};

/// The engine's record in the Redis registry the backend routes on.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FleetConfig {
    /// The base URL the API and the workers reach this engine at (`http://<host>:<port>`).
    /// Empty: the engine writes no record, and the backend calls the one engine at its own
    /// `OT_ENGINE_URL`.
    pub advertise_url: String,
    /// The kernel family of this build (`cpu`, `cuda-rtx30`, ...), reported for capacity planning.
    /// Empty when the deployment does not say.
    pub family: String,
    /// Seconds a record outlives its last refresh; the engine refreshes it every third of that,
    /// so a stopped or partitioned engine leaves the registry within this bound.
    pub heartbeat_ttl_s: u64,
}

impl FleetConfig {
    /// Whether this engine advertises itself.
    #[must_use]
    pub const fn advertised(&self) -> bool {
        !self.advertise_url.is_empty()
    }
}
