//! Why an assembly can fail.

/// What was wrong with the input to [`crate::assemble`].
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum AssembleError {
    /// A time is NaN or infinite, which orders nothing.
    #[error("{what} {index} has a time that is not finite")]
    NotFinite {
        /// What carries the time: `segment`, `word` or `turn`.
        what: &'static str,
        /// Its position in the input.
        index: usize,
    },
}
