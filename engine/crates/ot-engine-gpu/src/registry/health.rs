//! What the registry knows about each model's health: where it is, and why its last load did
//! not succeed, until a load succeeds. The server reads it for its per-role health
//! (`/healthz`'s `roles`, `/readyz?verbose`) and the load-failure counter.

use std::fmt;
use std::time::Instant;

use ot_engine_core::Class;

use super::ModelState;

/// Why a model's load did not succeed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[non_exhaustive]
pub enum FailureReason {
    /// The device allocator ran out while the adapter loaded, and evicting idle models did
    /// not make room.
    OutOfMemory,
    /// The governor's budget could not make room within `admission.load_wait_s`: every other
    /// resident model is busy, pinned or inside its minimum residency.
    InsufficientMemory,
    /// Anything else the adapter reported: missing files, a bad revision, a driver error.
    LoadFailed,
}

impl FailureReason {
    /// The snake-case name used as a metric label and in the health JSON.
    #[must_use]
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::OutOfMemory => "out_of_memory",
            Self::InsufficientMemory => "insufficient_memory",
            Self::LoadFailed => "load_failed",
        }
    }

    /// Whether asking again later may succeed without anyone changing the deployment.
    #[must_use]
    pub const fn retryable(self) -> bool {
        matches!(self, Self::OutOfMemory | Self::InsufficientMemory)
    }
}

impl fmt::Display for FailureReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// The last load of a model that did not succeed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LoadFailure {
    /// Why.
    pub reason: FailureReason,
    /// The registry's message, as the caller was answered.
    pub message: String,
    /// When, on the registry's clock.
    pub at: Instant,
}

/// One registered model's health.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ModelHealth {
    /// Where the model is.
    pub state: ModelState,
    /// The admission class it serves (its eviction order).
    pub class: Class,
    /// The last load that did not succeed, cleared by the next load that does.
    pub failure: Option<LoadFailure>,
}
