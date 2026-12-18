//! What can go wrong in the diarization runner, and what each failure means to the engine.

use std::time::Duration;

use ot_engine_core::{Class, EngineError, RejectReason, UserMessage};

/// Why a diarization or embedding unit failed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum DiarError {
    /// The request itself cannot be served (empty audio, a window outside the recording).
    #[error("invalid input: {0}")]
    InvalidInput(String),
    /// The device refused an allocation: the unit fails and a retry may succeed.
    #[error("device out of memory: {0}")]
    OutOfMemory(String),
    /// The CUDA context is unusable: the process must restart (the fault latch trips).
    #[error("device fault: {0}")]
    DeviceFault(String),
    /// A model call failed for one unit; the next unit may succeed.
    #[error("inference failed: {0}")]
    Inference(String),
    /// Clustering or reconstruction failed for one recording.
    #[error("clustering failed: {0}")]
    Post(String),
    /// A model could not be loaded or verified.
    #[error("model load failed: {0}")]
    Load(String),
    /// The request was cancelled before or while it ran.
    #[error("cancelled")]
    Cancelled,
    /// The runner's queue for this kind of work is full.
    #[error("the {0} queue is full")]
    QueueFull(Class),
    /// The runner is not running (it stopped or never started).
    #[error("the model runner is not running")]
    RunnerStopped,
}

impl DiarError {
    /// True when the CUDA context can no longer be trusted: the caller trips the fault latch.
    #[must_use]
    pub(crate) const fn is_device_fault(&self) -> bool {
        matches!(self, Self::DeviceFault(_))
    }

    /// The engine-wide error a stage returns for this failure.
    #[must_use]
    pub(crate) fn into_engine(self) -> EngineError {
        match self {
            Self::InvalidInput(m) => EngineError::InvalidArgument(UserMessage(m)),
            Self::OutOfMemory(m) => EngineError::Unavailable(format!("device out of memory: {m}")),
            Self::DeviceFault(m) => EngineError::Unavailable(format!("device fault: {m}")),
            Self::QueueFull(_) => EngineError::ResourceExhausted {
                reason: RejectReason::QueueFull,
                retry_after: Duration::from_secs(1),
            },
            Self::RunnerStopped => EngineError::Unavailable("the model runner stopped".into()),
            Self::Cancelled => EngineError::Cancelled,
            e @ (Self::Inference(_) | Self::Post(_) | Self::Load(_)) => {
                EngineError::Internal(e.to_string())
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn device_faults_are_unavailable_and_flagged() {
        let e = DiarError::DeviceFault("illegal address".into());
        assert!(e.is_device_fault());
        assert!(matches!(e.into_engine(), EngineError::Unavailable(_)));
        assert!(!DiarError::OutOfMemory("x".into()).is_device_fault());
    }

    #[test]
    fn a_full_queue_is_retryable_backpressure() {
        let e = DiarError::QueueFull(Class::Bulk).into_engine();
        assert!(e.retryable());
        assert!(matches!(
            e,
            EngineError::ResourceExhausted {
                reason: RejectReason::QueueFull,
                ..
            }
        ));
    }
}
