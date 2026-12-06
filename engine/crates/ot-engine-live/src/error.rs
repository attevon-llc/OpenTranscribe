//! Errors a live part reports when it cannot serve a session.

use crate::protocol::BusyReason;

/// Why a part could not open or serve a session.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum LiveError {
    /// Temporarily unable (no VRAM, model loading); the client gets `busy` and close 1013.
    #[error("busy: {}", .0.as_str())]
    Busy(BusyReason),
    /// A fault; the client gets a fatal `error`.
    #[error("{0}")]
    Failed(String),
}
