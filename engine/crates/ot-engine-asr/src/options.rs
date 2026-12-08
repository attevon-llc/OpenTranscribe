//! `AsrOptions`: exactly the `SubmitRequest.asr` fields of [MP §4.2], checked once before a job
//! reaches a backend.

use crate::error::AsrError;
use crate::types::Task;

/// The VAD fields of a request. Defaults are faster-whisper 1.2.1's `VadOptions`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct VadOptions {
    /// Whether speech detection decides what is sent (Whisper windows; Parakeet skips long
    /// silence only).
    pub enabled: bool,
    /// Probability at or above which a frame is speech.
    pub threshold: f32,
    /// Silence that ends a speech region, ms.
    pub min_silence_ms: u32,
    /// Shortest speech region kept, ms.
    pub min_speech_ms: u32,
    /// Padding added on each side of a region, ms.
    pub speech_pad_ms: u32,
}

impl Default for VadOptions {
    fn default() -> Self {
        Self {
            enabled: true,
            threshold: 0.5,
            min_silence_ms: 2000,
            min_speech_ms: 0,
            speech_pad_ms: 400,
        }
    }
}

/// The ASR part of a job request.
#[derive(Debug, Clone, PartialEq)]
pub struct AsrOptions {
    /// ISO 639-1 code, or `None` for detection.
    pub language: Option<String>,
    /// Transcribe or translate.
    pub task: Task,
    /// Beam width; 1 is greedy.
    pub beam: u32,
    /// Largest batch class this job may join; `None` lets the batcher choose.
    pub batch_class_cap: Option<u32>,
    /// Speech detection.
    pub vad: VadOptions,
    /// Words to bias decoding towards (Whisper `hotwords`).
    pub hotwords: Option<String>,
    /// Text that conditions the first window (Whisper `initial_prompt`).
    pub initial_prompt: Option<String>,
    /// Whisper's `hallucination_silence_threshold`, seconds.
    pub hallucination_silence_threshold: Option<f32>,
    /// Penalty for repeated tokens; 1.0 is none.
    pub repetition_penalty: f32,
    /// Always true: every engine returns word times ([MP §3.7]); false is refused.
    pub word_timestamps: bool,
    /// A live Whisper update decoded under the AlignAtt policy instead of the batch search; only
    /// a Whisper backend serves it, greedy (`beam` 1).
    pub alignatt: Option<AlignAttRequest>,
}

/// One live update of an utterance under AlignAtt (`ufal/SimulStreaming`'s
/// `PaddedAlignAttWhisper.infer`, Papi et al., Interspeech 2023): the buffer is decoded greedily
/// with the tokens earlier updates emitted forced after the start sequence, and the decoder's
/// cross-attention decides which of the new tokens are kept ([`crate::AlignAttOutcome`]). The
/// session keeps the state between updates; the backend is stateless.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct AlignAttRequest {
    /// Committed text of the utterance that no longer has audio in the buffer: it conditions the
    /// decode after `<|startofprev|>`, trimmed from its first word to fit the context.
    pub context: String,
    /// Tokens of chunks that left the buffer since the last answer: their text is appended to
    /// `context` first.
    pub retire: Vec<u32>,
    /// The tokens earlier updates emitted for the audio still in the buffer, in order.
    pub forced: Vec<u32>,
    /// The most attended frame of the previous update's last step.
    pub last_attend_frame: i64,
    /// The utterance's last update: its audio is complete.
    pub is_last: bool,
    /// Frames of 20 ms before the end of the audio where a token's attention stops the decode.
    pub frame_threshold: u32,
}

impl Default for AsrOptions {
    fn default() -> Self {
        Self {
            language: None,
            task: Task::Transcribe,
            beam: 5,
            batch_class_cap: None,
            vad: VadOptions::default(),
            hotwords: None,
            initial_prompt: None,
            hallucination_silence_threshold: None,
            repetition_penalty: 1.0,
            word_timestamps: true,
            alignatt: None,
        }
    }
}

impl AsrOptions {
    /// Checks the request before it reaches a backend.
    ///
    /// # Errors
    ///
    /// [`AsrError::Unsupported`] naming the field: `word_timestamps = false`, a zero beam or
    /// batch class cap, a VAD threshold outside [0, 1], a non-positive or non-finite repetition
    /// penalty or hallucination threshold, or an empty language code.
    pub fn validate(&self) -> Result<(), AsrError> {
        let bad = |what: &str| Err(AsrError::Unsupported(what.to_owned()));
        if !self.word_timestamps {
            return bad("word_timestamps = false: every engine returns word times");
        }
        if self.beam == 0 {
            return bad("beam must be at least 1");
        }
        if self.batch_class_cap == Some(0) {
            return bad("batch_class_cap must be at least 1");
        }
        if !(0.0..=1.0).contains(&self.vad.threshold) {
            return bad("vad.threshold must be in [0, 1]");
        }
        if !(self.repetition_penalty.is_finite() && self.repetition_penalty > 0.0) {
            return bad("repetition_penalty must be positive");
        }
        if self
            .hallucination_silence_threshold
            .is_some_and(|t| !(t.is_finite() && t > 0.0))
        {
            return bad("hallucination_silence_threshold must be positive");
        }
        if self
            .language
            .as_deref()
            .is_some_and(|l| l.trim().is_empty())
        {
            return bad("language must not be empty; omit it for detection");
        }
        if self.alignatt.is_some() && self.beam != 1 {
            return bad("alignatt decodes greedily: beam must be 1");
        }
        Ok(())
    }
}
