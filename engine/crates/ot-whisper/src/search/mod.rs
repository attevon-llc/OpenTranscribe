//! The host side of Whisper decoding (plan section 5.8).
//!
//! - [`options`]: the validated option surface.
//! - [`finish`]: step limits, final scores and hypothesis selection.

pub mod finish;
pub mod options;

pub use finish::{Hypothesis, avg_logprob, best_first, final_score, step_limit};
pub use options::{DecodeOptions, FallbackOptions, MAX_BEAM_SIZE, MAX_TARGET_POSITIONS};

use thiserror::Error;

/// A decode request this runtime cannot run.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum DecodeError {
    /// The option exists upstream but this runtime does not implement it.
    #[error("unsupported decode option: {0}")]
    Unsupported(&'static str),
    /// The value is out of range.
    #[error("invalid decode option: {0}")]
    Invalid(&'static str),
}
