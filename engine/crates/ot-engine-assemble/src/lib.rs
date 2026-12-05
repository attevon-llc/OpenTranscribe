//! Transcript post-processing, ported from the Python pipeline with Python as the golden oracle:
//! sentence splitting, segment dedup, speaker assignment and boundary resolution. It depends on
//! no other engine crate and does no I/O.
//!
//! Each step is the Python function of the same name, and its output equals the Python output
//! on the committed goldens (`backend/tests/fixtures/engine_assembly/`).

#![forbid(unsafe_code)]

mod assign;
mod clamp;
mod dedup;
mod punkt;
mod resegment;
mod sentences;
mod smooth;
mod text;
mod types;

pub use assign::assign_speakers;
pub use clamp::clamp_overlapping_timestamps;
pub use dedup::deduplicate_segments;
pub use punkt::{PunktError, PunktParams, PunktTokenizer};
pub use resegment::{
    MAX_MERGED_DURATION_S, finalize_segments, merge_consecutive_segments, resegment_by_speaker,
};
pub use sentences::split_sentences;
pub use smooth::{SmoothingConfig, smooth_word_speakers};
pub use types::{Granularity, Segment, Turn, Word};
