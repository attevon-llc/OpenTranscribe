//! The host side of Whisper decoding (plan section 5.8).
//!
//! - [`options`]: the validated option surface.
//! - [`finish`]: step limits, final scores and hypothesis selection.
//! - [`quality`]: compression ratio, log-probability and no-speech rules.
//! - [`fallback`]: temperature fallback (off by default, plan F12).
//! - [`segments`]: segments split at timestamp tokens.
//! - [`hallucination`]: `hallucination_silence_threshold`, the silence-before-hallucination rule.

pub mod fallback;
pub mod finish;
pub mod hallucination;
pub mod options;
pub mod quality;
pub mod segments;

pub use fallback::{Attempt, FallbackPlan, Next};
pub use finish::{Hypothesis, avg_logprob, best_first, final_score, finalize, step_limit};
pub use options::{DecodeOptions, FallbackOptions, MAX_BEAM_SIZE, MAX_TARGET_POSITIONS};
pub use quality::{Quality, compression_ratio, py_strip};
pub use segments::{Segment, Split, WindowSpan, split_by_timestamps};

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
