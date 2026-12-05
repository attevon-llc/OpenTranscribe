//! The speakrs adapter: the model runner, `Embed`, and the mapping of speakrs results onto the
//! engine's types (L1-E, docs/design/v080_opt_wave1_plan.md section 7).

#![forbid(unsafe_code)]

pub mod backend;
pub mod embed;
pub mod error;
pub mod h2d;
#[cfg(feature = "backend")]
pub mod load;
pub mod result;
#[cfg(feature = "backend")]
pub mod speakrs_backend;
pub mod types;

pub use backend::{DiarBackend, DiarCapabilities, Finisher, HostPcm};
pub use error::DiarError;
pub use types::{DiarOptions, Diarization, SpeakerLabel};
