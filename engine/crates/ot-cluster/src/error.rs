//! Why a clustering call is refused.

/// A refused call. Every variant is the caller's input or a limit, never a vector's content.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum ClusterError {
    /// `dim` is zero.
    #[error("dim must be at least 1")]
    ZeroDim,
    /// The vector buffer does not hold `ids.len() * dim` floats.
    #[error("{ids} ids of dimension {dim} need {expected} floats, got {got}")]
    VectorLength {
        /// Number of ids.
        ids: usize,
        /// Requested dimension.
        dim: usize,
        /// `ids * dim`.
        expected: usize,
        /// Floats supplied.
        got: usize,
    },
    /// `min_raw_cosine` is not a finite number in [-1, 1].
    #[error("min_raw_cosine must be a finite raw cosine in [-1, 1]")]
    Threshold,
    /// Two rows carry the same id.
    #[error("duplicate id at request rows {first} and {second}")]
    DuplicateId {
        /// First row with the id.
        first: usize,
        /// Second row with the id.
        second: usize,
    },
    /// More rows than the call may hold.
    #[error("{got} vectors exceed the limit of {max}")]
    TooManyVectors {
        /// Rows supplied.
        got: usize,
        /// The limit.
        max: usize,
    },
    /// A connected component is larger than its condensed matrix may be.
    #[error("a component of {size} vectors exceeds the limit of {max}")]
    ComponentTooLarge {
        /// Size of the component.
        size: usize,
        /// The limit.
        max: usize,
    },
    /// A step of the dendrogram names a cluster that does not exist yet.
    #[error("malformed dendrogram: step {step} merges a cluster that is not built yet")]
    MalformedDendrogram {
        /// The offending step.
        step: usize,
    },
    /// A pair source failed to lay out its block (an internal invariant, never the input).
    #[error("internal: {0}")]
    Internal(&'static str),
}
