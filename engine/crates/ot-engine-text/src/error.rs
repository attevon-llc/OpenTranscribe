//! `TextError`: why a `Text` call failed.

use ot_engine_core::EngineError;

use crate::roles::Role;

/// Why a `Text` call failed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum TextError {
    /// The engine-wide error, with its status code.
    #[error(transparent)]
    Engine(#[from] EngineError),
    /// This process does not serve the role (`FAILED_PRECONDITION`, reason
    /// `UNKNOWN_FEATURE`): the client routes the call to an engine that advertises it.
    #[error("this engine does not serve {0}")]
    RoleNotServed(Role),
    /// The role is served but not with this model (`FAILED_PRECONDITION`, reason
    /// `MODEL_NOT_SERVED`).
    #[error("this engine serves no {role} model {model:?}")]
    ModelNotServed {
        /// The role.
        role: Role,
        /// The requested model id.
        model: String,
    },
}
