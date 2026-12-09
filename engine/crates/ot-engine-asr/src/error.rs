//! What can go wrong in an ASR backend, and what each failure means to the engine.

use std::time::Duration;

use ot_engine_audio::spool::PcmError;
use ot_engine_core::{EngineError, RejectReason, UserMessage};

/// Why an ASR call failed.
#[derive(Debug, thiserror::Error)]
pub enum AsrError {
    /// The backend's queue is full; submit again after the hint. Returned instead of blocking.
    #[error("the ASR queue is full; retry after {retry_after_ms} ms")]
    Busy {
        /// When a retry may succeed.
        retry_after_ms: u64,
    },
    /// The model cannot be put on the card yet: it waited `admission.load_wait_s` for room.
    /// The detail names what it needs and what the budget holds.
    #[error("no VRAM for the model; retry after {retry_after_ms} ms: {detail}")]
    NoRoom {
        /// When a retry may succeed.
        retry_after_ms: u64,
        /// The registry's figures.
        detail: String,
    },
    /// The model can never be put on the card: the VRAM budget cannot hold it whatever else is
    /// evicted. Not retryable (`FAILED_PRECONDITION`, reason `EXCEEDS_VRAM_BUDGET`); the text
    /// carries the registry's figures.
    #[error("the model cannot be held under the VRAM budget: {0}")]
    ExceedsBudget(String),
    /// The job was cancelled before or while the window ran.
    #[error("cancelled")]
    Cancelled,
    /// The request asks for something this backend or model does not do (a task, a language,
    /// `word_timestamps = false`, an option out of range).
    #[error("unsupported: {0}")]
    Unsupported(String),
    /// The model's files are not provisioned or do not verify.
    #[error("model missing: {0}")]
    ModelMissing(String),
    /// The device refused an allocation; the window may succeed later or with a smaller batch
    /// (`RESOURCE_EXHAUSTED`, device bytes).
    #[error("out of device memory: {0}")]
    Oom(String),
    /// The runtime failed on this window.
    #[error("backend failure: {0}")]
    Backend(String),
    /// The backend's words broke the word rules: a bug in the backend, never the user's.
    #[error("invalid words: {0}")]
    Words(#[from] WordError),
    /// The window's PCM could not be read.
    #[error("PCM: {0}")]
    Pcm(#[from] PcmError),
}

/// The retry hint of a unit that ran out of device memory at run time.
const OOM_RETRY_MS: u64 = 5_000;

impl From<AsrError> for EngineError {
    fn from(err: AsrError) -> Self {
        match err {
            AsrError::Busy { retry_after_ms } => Self::ResourceExhausted {
                reason: RejectReason::QueueFull,
                retry_after: Duration::from_millis(retry_after_ms),
            },
            AsrError::NoRoom { retry_after_ms, .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: Duration::from_millis(retry_after_ms),
            },
            AsrError::ExceedsBudget(figures) => Self::ExceedsVramBudget(figures),
            AsrError::Cancelled => Self::Cancelled,
            AsrError::Unsupported(what) => Self::InvalidArgument(UserMessage(what)),
            AsrError::ModelMissing(what) => Self::FailedPrecondition(what),
            // A shortage the card may recover from once another model unloads or a batch ends:
            // the client's retry-later answer, not the infrastructure requeue `Unavailable` is
            // (that one burned its budget in 0.5 s and failed two files in the real-app run).
            AsrError::Oom(_) => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: Duration::from_millis(OOM_RETRY_MS),
            },
            other @ (AsrError::Backend(_) | AsrError::Words(_) | AsrError::Pcm(_)) => {
                Self::Internal(other.to_string())
            }
        }
    }
}

/// What a registry refusal means to a window: a wait past `admission.load_wait_s` is
/// [`AsrError::NoRoom`] with the registry's figures, a model that can never fit is
/// [`AsrError::ExceedsBudget`], a load that failed is
/// [`AsrError::ModelMissing`], memory that ran out is [`AsrError::Oom`].
#[cfg(any(feature = "native", feature = "parakeet-backend"))]
impl From<ot_engine_gpu::RegistryError> for AsrError {
    fn from(e: ot_engine_gpu::RegistryError) -> Self {
        use ot_engine_gpu::RegistryError;
        match e {
            RegistryError::Wait { retry_after, .. } => Self::Busy {
                retry_after_ms: u64::try_from(retry_after.as_millis()).unwrap_or(u64::MAX),
            },
            RegistryError::ResourceExhausted { retry_after, .. } => Self::NoRoom {
                retry_after_ms: u64::try_from(retry_after.as_millis()).unwrap_or(u64::MAX),
                detail: e.to_string(),
            },
            RegistryError::NoRoom { .. } => Self::ExceedsBudget(e.to_string()),
            RegistryError::UnitOutOfMemory { .. } | RegistryError::Shrink { .. } => {
                Self::Oom(e.to_string())
            }
            RegistryError::Load { error, .. } => Self::ModelMissing(error.to_string()),
            other => Self::Backend(other.to_string()),
        }
    }
}

/// A broken word rule (every engine has word timestamps).
/// Indexes are positions in the segment list and in the segment's words.
#[derive(Debug, Clone, PartialEq, thiserror::Error)]
pub enum WordError {
    /// A segment with text has no words.
    #[error("segment {segment} has text but no words")]
    MissingWords {
        /// Segment index.
        segment: usize,
    },
    /// A time or probability is NaN or infinite.
    #[error("segment {segment} word {word}: a value is not finite")]
    NotFinite {
        /// Segment index.
        segment: usize,
        /// Word index.
        word: usize,
    },
    /// The word is not inside `0 <= start < end <= limit`.
    #[error("segment {segment} word {word}: {start_s}..{end_s} is outside 0..{limit_s} or empty")]
    OutOfRange {
        /// Segment index.
        segment: usize,
        /// Word index.
        word: usize,
        /// The word's start.
        start_s: f64,
        /// The word's end.
        end_s: f64,
        /// The audio length plus the allowed slack.
        limit_s: f64,
    },
    /// The word starts before the word before it.
    #[error("segment {segment} word {word} starts before the word before it")]
    Unordered {
        /// Segment index.
        segment: usize,
        /// Word index.
        word: usize,
    },
    /// The probability is outside [0, 1].
    #[error("segment {segment} word {word}: probability {probability} is outside [0, 1]")]
    Probability {
        /// Segment index.
        segment: usize,
        /// Word index.
        word: usize,
        /// The value.
        probability: f32,
    },
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn running_out_of_device_memory_is_a_retry_later_answer() {
        let e = EngineError::from(AsrError::Oom("no workspace for a 1-item unit".into()));
        assert_eq!(
            e,
            EngineError::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: Duration::from_millis(OOM_RETRY_MS),
            }
        );
    }
}
