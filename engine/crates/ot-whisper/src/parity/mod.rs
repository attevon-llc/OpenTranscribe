//! Comparison helpers and reports shared by every Whisper kernel, stage and pipeline test.
//!
//! One home for the arithmetic of "does this agree with the oracle": FP16 ulp distance, relative
//! L2 and max-abs, the tolerance classes of the plan and their loader, token agreement, and the
//! two JSON documents the Python scorers read, written deterministically
//! (`ot-parity-score/v1` and `ot-parity-hyp/v1`). Kernel legs, the bench binary and the unit tests
//! all call these, so a number means the same thing everywhere.

mod hypothesis;
mod metrics;
mod report;
mod tokens;
mod tolerance;

use std::path::PathBuf;

pub use hypothesis::{HYPOTHESIS_SCHEMA, Hypothesis, HypothesisWord};
pub use metrics::{
    Agreement, compare_f16, compare_f16_grouped, compare_f32, ulp_distance_at_scale,
    ulp_distance_f16,
};
pub use report::{SCORE_SCHEMA, ScoreReport};
pub use tokens::{TokenAgreement, compare_tokens, token_edit_distance};
pub use tolerance::{Tolerance, ToleranceFile, Verdict};

/// What can go wrong comparing, loading tolerances or writing a parity document
#[derive(Debug, thiserror::Error)]
pub enum ParityError {
    /// Two sequences that must be as long as each other are not
    #[error("length mismatch: {actual} values against {expected} expected")]
    LengthMismatch {
        /// Length of the sequence under test
        actual: usize,
        /// Length of the oracle's sequence
        expected: usize,
    },
    /// A kernel or the tolerance file names a class that is not defined
    #[error("tolerance class {0:?} is not defined")]
    UnknownClass(String),
    /// A kernel has no entry in the tolerance file; there is no default that passes
    #[error("kernel {0:?} has no tolerance entry")]
    UnknownKernel(String),
    /// A kernel override is looser than its class and says nothing about why
    #[error("kernel {0:?} loosens its class without a reason")]
    LooseWithoutReason(String),
    /// A metric name was added twice to one report
    #[error("metric {0:?} is already in the report")]
    DuplicateMetric(String),
    /// A hypothesis word the scorer would reject
    #[error("word {index}: {reason}")]
    BadWord {
        /// Position of the word in the hypothesis
        index: usize,
        /// What is wrong with it
        reason: String,
    },
    /// A recording or system id that is empty or could leave its output directory
    #[error("id {0:?} is not usable as a file name")]
    BadRecordingId(String),
    /// The tolerance file is not valid TOML for its schema
    #[error("tolerance file: {0}")]
    Toml(#[from] toml::de::Error),
    /// A document could not be serialised or parsed as JSON
    #[error("json: {0}")]
    Json(serde_json::Error),
    /// A file could not be read or written
    #[error("{path}: {source}")]
    Io {
        /// The file or directory involved
        path: PathBuf,
        /// The operating system's error
        source: std::io::Error,
    },
}
