//! The speakrs adapter: the model runner, `Embed`, and the mapping of speakrs results onto the
//! engine's types (the v0.8.0 engine foundation design notes section 7).
//!
//! Everything above [`backend::DiarBackend`] is model-free and tested on the scripted `fake` backend: the runner
//! thread, the unit forming, the stages, the window rule and pooling. The real backend over
//! speakrs sits behind a backend feature (`cpu`, `cuda-rtx30`, `cuda`) and loads **one** weight
//! copy that serves diarization and `Embed` (plan F4).

#![forbid(unsafe_code)]

pub mod backend;
pub mod bank;
pub mod embed;
pub mod error;
#[cfg(any(test, feature = "test-support"))]
pub mod fake;
pub mod gender;
#[cfg(feature = "gender")]
pub mod gender_model;
pub mod h2d;
pub mod lease_watch;
pub mod live;
#[cfg(feature = "backend")]
pub mod load;
#[cfg(feature = "backend")]
pub mod recipe;
pub mod result;
pub mod runner;
#[cfg(feature = "backend")]
pub mod speakrs_backend;
pub mod stage;
pub mod tune;
pub mod types;

pub use backend::{DiarBackend, DiarCapabilities, Finisher, HostPcm};
pub use error::DiarError;
pub use gender::{GenderClassifier, GenderError, GenderPolicy, SpeakerGender};
pub use live::{LocalActivity, MaskedItem};
pub use runner::{DEFAULT_LIVE_FOLLOW_UP, DiarRequest, Runner, RunnerConfig, RunnerHandle};
pub use stage::{
    DiarDone, DiarJob, DiarizationStage, EmbedDone, EmbedItemResult, EmbedItemSpec, EmbedJob,
    EmbedStage, Skip,
};
pub use types::{DiarOptions, Diarization, Math, SpeakerLabel};
