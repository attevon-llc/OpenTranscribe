//! What the CPU compute layer refuses.

/// A failed CPU operation.
#[derive(Debug, thiserror::Error)]
pub enum CpuError {
    /// The operands do not fit each other or their buffers.
    #[error("shape: {0}")]
    Shape(String),
    /// The thread pool could not start.
    #[error("the CPU thread pool could not start: {0}")]
    Pool(String),
}
