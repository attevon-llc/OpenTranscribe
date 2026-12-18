//! Transcript post-processing, ported from the Python pipeline with Python as the golden oracle:
//! sentence splitting, segment dedup, speaker assignment and boundary resolution, and the
//! dropping of hesitation sounds ([`drop_fillers`]). It depends on
//! no other engine crate and does no I/O.
//!
//! The entry point is [`assemble`], which runs the steps in the order the Python finalize stage
//! does: [`clean_segments`] (sentence splitting, [`deduplicate_segments`], overlap clamping), then
//! [`assign_speakers`], then [`finalize_segments`] (boundary smoothing, resegmentation at speaker
//! changes, merging). Each step is the Python function of the same name, and its output equals
//! the Python output on the committed goldens (`backend/tests/fixtures/engine_assembly/`).
//!
//! The acoustic re-check of short words' speakers ([`Recheck`]) is the pure decision only: it needs
//! speaker embeddings of the candidate words, which the caller makes between
//! [`assign_transcript`] and [`finish_transcript`]. Not ported: the per-user cleanup of garbage
//! words, which stays where transcripts are saved.

#![forbid(unsafe_code)]

mod assemble;
mod assign;
mod clamp;
mod dedup;
mod error;
mod fillers;
mod punkt;
mod recheck;
mod resegment;
mod sentences;
mod smooth;
pub mod text;
mod types;

pub use assemble::{
    AssembleConfig, Assigned, SOLO_SPEAKER, assemble, assign_transcript, clean_segments,
    finish_transcript,
};
pub use assign::assign_speakers;
pub use clamp::clamp_overlapping_timestamps;
pub use dedup::deduplicate_segments;
pub use error::AssembleError;
pub use fillers::drop_fillers;
pub use punkt::{PunktError, PunktParams, PunktTokenizer};
pub use recheck::{
    Candidate, Centroid, DEFAULT_COSINE_MARGIN, DEFAULT_MAX_WORD_DUR_S, DISPUTED_MARGIN_S, Recheck,
    RecheckConfig, Span, WINDOW_PAD_S,
};
pub use resegment::{
    MAX_MERGED_DURATION_S, finalize_segments, merge_consecutive_segments, resegment_by_speaker,
};
pub use sentences::split_sentences;
pub use smooth::{SmoothingConfig, smooth_word_speakers};
pub use types::{Granularity, Segment, Turn, Word};
