//! Why the registry could not serve a request, and what each answer means on the wire.

use std::fmt;
use std::time::Duration;

use ot_engine_core::{EngineError, RejectReason};

use super::{LoadError, policy};
use crate::governor::{ModelId, Room};

/// Why the registry could not serve a request.
#[derive(Debug, Clone, thiserror::Error)]
#[non_exhaustive]
pub enum RegistryError {
    /// No model with this id is registered.
    #[error("model {0} is not registered")]
    Unknown(ModelId),
    /// A model with this id is already registered.
    #[error("model {0} is registered twice")]
    Duplicate(ModelId),
    /// The model cannot load yet; ask again after the hint.
    #[error("model {model} is waiting for device memory; retry after {retry_after:?}")]
    Wait {
        /// The model asked for.
        model: ModelId,
        /// When asking again may succeed.
        retry_after: Duration,
    },
    /// The request waited `admission.load_wait_s` for its model.
    #[error(
        "model {model} could not be loaded within admission.load_wait_s: {room}; {} MiB of \
         that is idle now, work in flight holds the rest",
        idle_bytes.div_ceil(crate::governor::MIB)
    )]
    ResourceExhausted {
        /// The model asked for.
        model: ModelId,
        /// When a retry may succeed.
        retry_after: Duration,
        /// The books when it gave up.
        room: Room,
        /// What eviction could give back for this model now: cached workspaces and idle lazy
        /// models. The governor's `room.evictable_bytes` also counts models with work in flight,
        /// which the registry never evicts.
        idle_bytes: u64,
    },
    /// The model cannot be held under this budget, whatever else is evicted: waiting would not
    /// help, only a bigger `gpu.vram_budget_mb` or fewer pinned models would
    /// ([`EngineError::ExceedsVramBudget`], not retryable).
    #[error("model {model} can never be loaded under this VRAM budget: {room}")]
    NoRoom {
        /// The model asked for.
        model: ModelId,
        /// The books.
        room: Room,
    },
    /// `registry.load_order` forbids loading this model while a later one is pinned on the card.
    #[error("registry.load_order puts {model} before {loaded_after}, which is pinned and loaded")]
    LoadOrder {
        /// The model asked for.
        model: ModelId,
        /// The pinned model listed after it.
        loaded_after: ModelId,
    },
    /// The model is loading, unloading, pinned, or has queued or running work, so it stays.
    #[error("model {0} is loading, pinned or in use")]
    InUse(ModelId),
    /// The adapter's loader failed.
    #[error("loading {model}: {error}")]
    Load {
        /// The model.
        model: ModelId,
        /// What failed.
        error: LoadError,
    },
    /// No workspace for a unit of `class` items, even after eviction: the batcher forms
    /// smaller batches from now on (the cap is already lowered).
    #[error("no workspace for a {class}-item unit of {model}; batch class cap is now {class_cap}")]
    Shrink {
        /// The model.
        model: ModelId,
        /// The unit size that did not fit.
        class: u32,
        /// The cap after the shrink.
        class_cap: u32,
    },
    /// The unit ran out of device memory twice; only this unit fails, and it may be retried
    /// (`RESOURCE_EXHAUSTED`, device bytes).
    #[error("a {class}-item unit of {model} ran out of device memory twice")]
    UnitOutOfMemory {
        /// The model.
        model: ModelId,
        /// The unit size.
        class: u32,
    },
}

impl From<RegistryError> for EngineError {
    fn from(e: RegistryError) -> Self {
        match e {
            RegistryError::Wait { retry_after, .. }
            | RegistryError::ResourceExhausted { retry_after, .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after,
            },
            // Waiting would not help: a retry-later answer made clients resubmit for hours.
            RegistryError::NoRoom { .. } => Self::ExceedsVramBudget(e.to_string()),
            RegistryError::Shrink { .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: policy::MIN_RETRY,
            },
            // Memory that ran out under a unit frees itself as other work ends: a busy answer
            // the client backs off on, never UNAVAILABLE (the backend's infrastructure requeue).
            RegistryError::UnitOutOfMemory { .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: policy::BUSY_RETRY,
            },
            RegistryError::LoadOrder { .. } | RegistryError::InUse(_) => {
                Self::FailedPrecondition(e.to_string())
            }
            RegistryError::Load { .. } => Self::Unavailable(e.to_string()),
            RegistryError::Unknown(_) | RegistryError::Duplicate(_) => {
                Self::Internal(e.to_string())
            }
        }
    }
}

/// How a unit failed, as its executor reports it to [`ModelRegistry::run_unit`](super::ModelRegistry::run_unit).
#[derive(Debug)]
pub enum UnitError<E> {
    /// An allocation inside the unit failed (rule 5 applies).
    OutOfMemory,
    /// Anything else; returned to the caller unchanged.
    Failed(E),
}

/// Why [`ModelRegistry::run_unit`](super::ModelRegistry::run_unit) returned no result.
#[derive(Debug, thiserror::Error)]
pub enum RunError<E: fmt::Display> {
    /// Memory or registry state.
    #[error(transparent)]
    Registry(#[from] RegistryError),
    /// The executor's own error.
    #[error("{0}")]
    Failed(E),
}
