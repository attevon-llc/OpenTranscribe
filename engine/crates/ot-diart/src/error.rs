//! The one error type of the crate.

/// What went wrong in a clustering, aggregation or binarise call.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum DiartError {
    /// A buffer's length does not match its declared shape.
    #[error("{what}: {got} values for a declared shape of {want}")]
    Shape {
        /// Which buffer.
        what: &'static str,
        /// Values given.
        got: usize,
        /// Values the shape needs.
        want: usize,
    },
    /// A setting is outside its range.
    #[error("invalid {name}: {reason}")]
    Config {
        /// The setting.
        name: &'static str,
        /// Why it is rejected.
        reason: &'static str,
    },
    /// More local speakers than global centres: the assignment would leave a row unassigned.
    #[error("{local} local speakers do not fit {centers} centres")]
    TooManyLocalSpeakers {
        /// Local speakers of the window.
        local: usize,
        /// `max_speakers`.
        centers: usize,
    },
    /// The embedding size changed after the centres were created.
    #[error("embedding size {got}, the centres have {want}")]
    EmbeddingSize {
        /// Size given.
        got: usize,
        /// Size of the centres.
        want: usize,
    },
    /// A window has no frames to crop from.
    #[error("a buffer needs at least one frame")]
    EmptyBuffer,
    /// The assignment solver was handed a matrix it cannot take.
    #[error("assignment matrix {rows}x{cols} rejected: {reason}")]
    Assignment {
        /// Rows.
        rows: usize,
        /// Columns.
        cols: usize,
        /// Why.
        reason: String,
    },
    /// An assignment points at a centre that does not exist yet.
    #[error("assignment to centre {0}, which is not active")]
    UnknownCenter(usize),
}
