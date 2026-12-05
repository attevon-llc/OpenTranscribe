//! Automatic speech recognition for the engine: the backend traits and the types every family
//! shares, the request options, the model descriptors, the calibration step and the word
//! validation that every backend's output passes (Wave 2 plan sections 2.3 to 2.5).
//!
//! The backends live in feature-gated modules: Parakeet through scriptrs (`parakeet`, L2-A) and
//! Whisper on CTranslate2 (`ct2`, `ct2-cuda`, L2-B).

#![forbid(unsafe_code)]

pub mod descriptors;
pub mod types;

pub use descriptors::{
    DescriptorError, Descriptors, LanguageSet, Licence, ModelDescriptor, Runtime, Tier,
    WordNormaliser,
};
pub use types::{Family, Task};
