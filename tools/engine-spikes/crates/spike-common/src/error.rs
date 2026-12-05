//! The one error type every spike returns.

use std::path::PathBuf;

/// What can go wrong in a spike. Each variant says what failed and on which input.
#[derive(Debug, thiserror::Error)]
pub enum SpikeError {
    /// A file could not be read or written.
    #[error("{op} {}: {source}", path.display())]
    Io {
        /// What was being done (`read`, `write`, `create dir`).
        op: &'static str,
        /// The path involved.
        path: PathBuf,
        /// The underlying error.
        source: std::io::Error,
    },
    /// JSON could not be parsed or produced.
    #[error("json {context}: {source}")]
    Json {
        /// Which document.
        context: String,
        /// The underlying error.
        source: serde_json::Error,
    },
    /// A WAV file is unreadable or not 16 kHz mono.
    #[error("wav {context}: {reason}")]
    Wav {
        /// Which file.
        context: String,
        /// Why it was rejected.
        reason: String,
    },
    /// The GPU target is unsafe or ambiguous. The spike refuses to run.
    #[error("gpu target refused: {0}")]
    GpuTarget(String),
    /// NVML failed (driver missing, device index unknown).
    #[error("nvml: {0}")]
    Nvml(String),
    /// An input file or CLI value is malformed.
    #[error("invalid input: {0}")]
    Invalid(String),
    /// An engine crate (speakrs, scriptrs, ct2rs, cudakit) returned an error.
    #[error("{context}: {message}")]
    Engine {
        /// What the spike was doing.
        context: String,
        /// The engine's own message.
        message: String,
    },
}

impl SpikeError {
    /// Wrap an engine error with the step that was running.
    pub fn engine(context: impl Into<String>, error: impl std::fmt::Display) -> Self {
        Self::Engine {
            context: context.into(),
            message: error.to_string(),
        }
    }
}

/// Shorthand used across the workspace.
pub type Result<T> = std::result::Result<T, SpikeError>;
