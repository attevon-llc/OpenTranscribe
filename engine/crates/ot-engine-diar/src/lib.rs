//! The speakrs adapter: the model runner, `Embed`, and the mapping of speakrs results onto the
//! engine's types (L1-E, docs/design/v080_opt_wave1_plan.md section 7).

#![forbid(unsafe_code)]

pub mod embed;
pub mod error;
pub mod h2d;
pub mod result;
pub mod types;

pub use error::DiarError;
pub use types::{DiarOptions, Diarization, SpeakerLabel};
