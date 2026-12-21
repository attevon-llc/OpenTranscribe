//! `EngineError`: the engine-wide error, one variant per gRPC status code.

use std::fmt;
use std::time::Duration;

use crate::admission::RejectReason;

/// A message that is safe to show to the person who uploaded the file (no paths, no secrets,
/// no internal detail). The Python side maps these onto its existing user-facing texts.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UserMessage(pub String);

impl fmt::Display for UserMessage {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// Engine-wide errors map one-to-one onto gRPC status codes.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum EngineError {
    /// Refused by admission; retry after the hint (`RESOURCE_EXHAUSTED`).
    #[error("resource exhausted ({reason}); retry after {retry_after:?}")]
    ResourceExhausted {
        /// Which budget was full.
        reason: RejectReason,
        /// When a retry may succeed.
        retry_after: Duration,
    },
    /// Draining, not ready, CUDA fault: infrastructure requeue (`UNAVAILABLE`).
    #[error("unavailable: {0}")]
    Unavailable(String),
    /// Bad request or undecodable media: the file is in ERROR (`INVALID_ARGUMENT`).
    #[error("invalid argument: {0}")]
    InvalidArgument(UserMessage),
    /// Contract, feature or model revision mismatch (`FAILED_PRECONDITION`).
    #[error("failed precondition: {0}")]
    FailedPrecondition(String),
    /// The request needs more device memory than this engine's VRAM budget can hold whatever
    /// else is evicted (`FAILED_PRECONDITION`, reason `EXCEEDS_VRAM_BUDGET`). Not retryable: only
    /// the operator changes it, with a bigger `gpu.vram_budget_mb`, fewer pinned models or a
    /// smaller model. The text carries the registry's figures.
    #[error("exceeds the VRAM budget: {0}")]
    ExceedsVramBudget(String),
    /// A model the request names, or the deployment chose for it, is not served by this engine
    /// (`FAILED_PRECONDITION`, reason `MODEL_NOT_SERVED`). Not retryable: installing the model,
    /// or choosing another, does it. The text names the model.
    #[error("model not served: {0}")]
    ModelNotServed(String),
    /// The job's deadline passed (`DEADLINE_EXCEEDED`).
    #[error("deadline exceeded")]
    DeadlineExceeded,
    /// The job was cancelled (`CANCELLED`).
    #[error("cancelled")]
    Cancelled,
    /// A bug or an unexpected failure (`INTERNAL`).
    #[error("internal: {0}")]
    Internal(String),
}

impl EngineError {
    /// Whether a client may retry the same request (and should, after `retry_after`).
    #[must_use]
    pub const fn retryable(&self) -> bool {
        matches!(
            self,
            Self::ResourceExhausted { .. } | Self::Unavailable(_) | Self::DeadlineExceeded
        )
    }

    /// Label value of `ot_engine_jobs_total{outcome}` for a job that ended with this error.
    #[must_use]
    pub(crate) const fn outcome(&self) -> crate::metrics::JobOutcome {
        use crate::metrics::JobOutcome;
        match self {
            Self::ResourceExhausted { .. } | Self::Unavailable(_) => JobOutcome::Unavailable,
            Self::InvalidArgument(_) => JobOutcome::InvalidArgument,
            Self::FailedPrecondition(_) | Self::ExceedsVramBudget(_) | Self::ModelNotServed(_) => {
                JobOutcome::FailedPrecondition
            }
            Self::DeadlineExceeded => JobOutcome::DeadlineExceeded,
            Self::Cancelled => JobOutcome::Cancelled,
            Self::Internal(_) => JobOutcome::Internal,
        }
    }
}

/// The error a [`crate::stage::Stage`] returns. The same type as [`EngineError`], so a stage's
/// failure reaches the client with the status the stage chose.
pub type StageError = EngineError;
