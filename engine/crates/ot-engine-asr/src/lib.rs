//! Automatic speech recognition for the engine: the backend traits and the types every family
//! shares, the request options, the model descriptors, the calibration step and the word
//! validation that every backend's output passes (Wave 2 plan sections 2.3 to 2.5).
//!
//! A backend implements [`AsrBackend`]: its [`WindowPlanner`] turns the VAD stream into
//! [`WindowSpec`]s, `submit` takes them without blocking, and each [`WindowResult`] arrives on a
//! bounded [`WindowSink`] after [`calibration::finish_segments`] has applied the model's timing
//! offset once and [`validate_words`] has checked the words.
//!
//! The backends live in feature-gated modules: Parakeet through scriptrs (`parakeet`, L2-A) and
//! Whisper on CTranslate2 (`ct2`, `ct2-cuda`, L2-B). [`whisper`] holds the Whisper word timing
//! both Whisper runtimes share.

#![forbid(unsafe_code)]

pub mod backend;
pub mod calibration;
pub mod descriptors;
pub mod error;
pub mod options;
pub mod parakeet;
#[cfg(feature = "test-fakes")]
pub mod testing;
pub mod types;
pub mod validate;
pub mod whisper;

pub use backend::{
    AsrBackend, DeadlineElapsed, LanguageIdentifier, PcmSource, SinkClosed, Submission,
    WindowFailure, WindowOutcome, WindowPlanner, WindowSink, WindowStream, window_channel,
};
pub use calibration::{apply_offset, finish_segments};
pub use descriptors::{
    DescriptorError, Descriptors, LanguageSet, Licence, ModelDescriptor, Runtime, Tier,
    WordNormaliser,
};
pub use error::{AsrError, WordError};
pub use options::{AlignAttRequest, AsrOptions, VadOptions};
pub use ot_engine_audio::spool::{PcmError, PcmRead};
pub use types::{
    AlignAttOutcome, AsrCapabilities, CheckedSegments, Family, LanguageScore, Segment, Task,
    WindowResult, WindowSpec, WindowStats, Word,
};
pub use validate::validate_words;
