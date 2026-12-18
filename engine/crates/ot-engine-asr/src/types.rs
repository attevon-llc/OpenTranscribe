//! The types every ASR family shares.

use std::ops::Range;

use serde::Deserialize;

use crate::descriptors::LanguageSet;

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

/// One word. Times are seconds on the ORIGINAL file timeline, after calibration.
#[derive(Debug, Clone, PartialEq)]
pub struct Word {
    /// The word as the model wrote it (leading space and punctuation kept).
    pub text: String,
    /// Start, seconds.
    pub start_s: f64,
    /// End, seconds; after `start_s`.
    pub end_s: f64,
    /// Model confidence in [0, 1].
    pub probability: f32,
}

/// One segment of a window's transcript, with its words.
#[derive(Debug, Clone, PartialEq)]
pub struct Segment {
    /// The segment's text.
    pub text: String,
    /// Start, seconds on the original timeline.
    pub start_s: f64,
    /// End, seconds on the original timeline.
    pub end_s: f64,
    /// Every word of `text`, in order; never empty when `text` has any non-whitespace.
    pub words: Vec<Word>,
    /// Mean token log-probability (Whisper).
    pub avg_logprob: Option<f32>,
    /// Probability of the no-speech token (Whisper).
    pub no_speech_prob: Option<f32>,
}

/// A model window. `spans` are sample ranges at 16 kHz on the original timeline, in order.
/// Whisper windows hold several spans (faster-whisper concatenates speech); Parakeet slices hold
/// one.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WindowSpec {
    /// Position of the window in its job; results are reordered by it.
    pub index: u32,
    /// The audio the window is made of.
    pub spans: Vec<Range<u64>>,
}

impl WindowSpec {
    /// Samples the window holds, over all spans.
    #[must_use]
    pub fn samples(&self) -> u64 {
        self.spans
            .iter()
            .map(|s| s.end.saturating_sub(s.start))
            .sum()
    }

    /// From the first span's start to the last span's end; `None` for no spans.
    #[cfg(any(test, feature = "parakeet-backend", feature = "test-fakes"))]
    #[must_use]
    pub(crate) fn bounds(&self) -> Option<Range<u64>> {
        Some(self.spans.first()?.start..self.spans.last()?.end)
    }
}

/// A detected or emitted language with its probability.
#[derive(Debug, Clone, PartialEq)]
pub struct LanguageScore {
    /// ISO 639-1 code as the model names it (`en`, `de`, ...).
    pub code: String,
    /// Probability in [0, 1].
    pub probability: f32,
}

/// What one window cost (transfers are counted, not assumed).
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct WindowStats {
    /// Seconds the window waited in its batcher.
    pub queue_s: f64,
    /// This window's share of its batch's compute, seconds.
    pub compute_s: f64,
    /// Host to device bytes issued for it (exact for uploads, declared for CT2 internals).
    pub h2d_bytes: u64,
    /// Device to host bytes issued for it.
    pub d2h_bytes: u64,
}

/// One finished window: calibrated, validated segments plus what the model said about it.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowResult {
    /// The window's [`WindowSpec::index`].
    pub index: u32,
    /// Segments in time order, produced by [`crate::calibration::finish_segments`].
    pub segments: CheckedSegments,
    /// The language the window's tokens carry, where the model reports one.
    pub language: Option<LanguageScore>,
    /// Mean token confidence over the window.
    pub mean_token_confidence: f32,
    /// Queue, compute and transfer figures.
    pub stats: WindowStats,
    /// What the AlignAtt policy kept, for a window decoded under it ([`crate::AlignAttRequest`]).
    pub alignatt: Option<AlignAttOutcome>,
}

/// What a live update under AlignAtt leaves for the next: the segments of its [`WindowResult`]
/// hold the words of `tokens`.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct AlignAttOutcome {
    /// The new tokens the policy kept, which the next update forces after the earlier ones.
    pub tokens: Vec<u32>,
    /// The most attended frame of this update's last step.
    pub last_attend_frame: i64,
    /// The context after the retired tokens were added and the front trimmed: the next update's
    /// [`crate::AlignAttRequest::context`].
    pub context: String,
}

/// Segments that went through the one calibration step and passed [`crate::validate_words`].
/// Only [`crate::calibration::finish_segments`] builds one, so a result cannot skip either step
/// or be calibrated twice.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct CheckedSegments(pub(crate) Vec<Segment>);

impl CheckedSegments {
    /// The segments.
    #[must_use]
    pub fn as_slice(&self) -> &[Segment] {
        &self.0
    }

    /// The segments, owned.
    #[must_use]
    pub fn into_vec(self) -> Vec<Segment> {
        self.0
    }
}

/// What a loaded backend can do.
#[derive(Debug, Clone, PartialEq)]
pub struct AsrCapabilities {
    /// The model family.
    pub family: Family,
    /// Languages it transcribes.
    pub languages: LanguageSet,
    /// Whether `task = translate` is served.
    pub translate: bool,
    /// Whether hotwords bias decoding.
    pub vocabulary_boost: bool,
    /// Resolution of its word times.
    pub timestamp_grid_ms: u16,
    /// Longest window it accepts, seconds.
    pub max_window_s: f32,
    /// Runs on the CPU.
    pub cpu: bool,
    /// Runs on CUDA.
    pub cuda: bool,
}
