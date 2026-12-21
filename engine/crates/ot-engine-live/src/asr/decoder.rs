//! The interface a re-decode engine kind implements: decode one window of audio into timed
//! words and the decoder's own segment ends.
//!
//! LocalAgreement-2 treats the recogniser as a black box (whisper_streaming, Machacek, Dabre and
//! Bojar, arXiv:2307.14743, section 3), so one commit policy ([`super::agreement`]) and one
//! session loop ([`super::redecode`]) serve every family; a family is only a [`FamilyDecoder`].
//! `parakeet.rs` and `whisper.rs` implement it.

use ot_engine_asr::{AlignAttOutcome, AlignAttRequest, ModelHold};

use crate::error::LiveError;
use crate::protocol::LiveEngineKind;

/// One decoded word. In a [`Decoded`] the times are seconds from the start of the window the
/// decoder was given; everywhere else (the committed words, the events) they are session
/// seconds.
#[derive(Debug, Clone, PartialEq)]
pub struct TimedWord {
    /// Start, seconds.
    pub start: f64,
    /// End, seconds.
    pub end: f64,
    /// The word as the model wrote it. A family whose words carry their leading space
    /// ([`FamilyDecoder::word_separator`] is empty) keeps it.
    pub text: String,
    /// Model confidence in [0, 1].
    pub conf: f32,
}

/// What a decoder returns for one window.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Decoded {
    /// The words, in order, times relative to the window start.
    pub words: Vec<TimedWord>,
    /// Where the decoder's own segments end, relative to the window start, in order. The commit
    /// policy trims the audio buffer only at one of these, and only inside committed text.
    pub segment_ends: Vec<f64>,
    /// For a window decoded under AlignAtt ([`DecodeRequest::alignatt`]): what the policy kept;
    /// the words are those tokens' words.
    pub alignatt: Option<AlignAttOutcome>,
}

/// One window to decode. Borrowed from the batch the engine formed.
#[derive(Debug, Clone, Copy)]
pub struct DecodeRequest<'a> {
    /// The live session, for a decoder that keeps per-session state (a locked language).
    pub session_uuid: &'a str,
    /// BCP-47 language of the session, or `auto`.
    pub language: &'a str,
    /// The window: PCM16 mono at 16 kHz.
    pub samples: &'a [i16],
    /// Committed text that precedes the window, at most the configured number of characters;
    /// a decoder with no prompt (Parakeet) ignores it.
    pub prompt: &'a str,
    /// Seconds of the window since the voice activity's speech start: how much of it is speech
    /// by the endpointer's reckoning, not the pre-roll before it. A decoder that must not decide
    /// on a few moments of speech (a language identification) reads it.
    pub voiced_s: f64,
    /// Decode under AlignAtt ([`super::alignatt`]) with this state instead of re-decoding for
    /// LocalAgreement-2; only a Whisper decoder takes it.
    pub alignatt: Option<&'a AlignAttRequest>,
}

/// A model family served by re-decoding a window.
///
/// Called from the engine's worker thread, never from a tokio worker; `decode` may block on the
/// device. The engine forms the batch so that no two requests belong to one session.
pub trait FamilyDecoder: Send + Sync {
    /// The engine kind this decoder serves.
    fn kind(&self) -> LiveEngineKind;
    /// The model id `ready` reports.
    fn model(&self) -> &str;
    /// What joins words into text: a space, or nothing for a family whose words carry their
    /// leading space.
    fn word_separator(&self) -> &'static str;
    /// The most windows `decode` takes in one call.
    fn max_batch(&self) -> usize;
    /// Decodes every request; the result at index `i` answers `batch[i]`.
    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>>;
    /// The session will send no more windows: a decoder that keeps per-session state (a locked
    /// language) drops it. Called once per session, from whichever thread releases it last.
    fn end_session(&self, _session_uuid: &str) {}
    /// Keeps the decoder's model on the card while the returned guard lives
    /// ([`ot_engine_asr::AsrBackend::hold`]); a session takes it when it opens and drops it when
    /// it is released, so a batch load never evicts the model between two of its windows.
    /// `None` when nothing could evict the model.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the model cannot be held (it is no longer registered).
    fn hold(&self) -> Result<Option<ModelHold>, LiveError> {
        Ok(None)
    }
    /// A session opens on the model `model` names (the deployment's chosen offline model; `None`
    /// for the decoder's own): it decodes every window on it and keeps it on the card with the
    /// returned guard ([`Self::hold`]) until it is released. A family with one model holds it.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the model cannot be held.
    fn open_session(
        &self,
        _session_uuid: &str,
        _model: Option<&str>,
    ) -> Result<Option<ModelHold>, LiveError> {
        self.hold()
    }
    /// The model id a session opened on `model` reports in `ready` and in its provenance: the
    /// model that decodes it. A family with one model reports [`Self::model`].
    fn session_model(&self, _model: Option<&str>) -> String {
        self.model().to_owned()
    }
}
