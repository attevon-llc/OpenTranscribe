//! The types every ASR family shares (Wave 2 plan section 2.3).

use serde::Deserialize;

/// A model family.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Family {
    /// NVIDIA Parakeet TDT, through scriptrs.
    Parakeet,
    /// OpenAI Whisper and its fine-tunes.
    Whisper,
}

/// What the model is asked to produce.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Task {
    /// Text in the spoken language.
    #[default]
    Transcribe,
    /// English text from any spoken language (Whisper weights that support it).
    Translate,
}
