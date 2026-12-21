//! [`WhisperDecoder`]: re-decode windows on the engine's Whisper backend.
//!
//! The same weights and the same runtime as batch transcription (`ot-whisper`, behind
//! `ot_engine_asr::AsrBackend`): each window is one job of class `Live`, so live shares the model
//! copy, the word assembly and the model runner's class order with batch.
//!
//! Three things are Whisper's own:
//!
//! - **Prompt.** The committed text that precedes the buffer conditions each decode
//!   (`initial_prompt`), at most [`MAX_PROMPT_CHARS`] characters, the newest kept
//!   (whisper_streaming's `prompt()`, `whisper_online.py`: characters, not words).
//! - **Words** carry their leading space, as Whisper writes them, so the word separator is
//!   empty and the commit policy compares them exactly as the reference does.
//! - **Language.** Whisper identifies the language itself, but only a session whose language is
//!   `auto` needs it, and once: an identification is locked for the session (keyed by the
//!   session uuid) and every later window decodes in it. Re-identifying each re-decode would let
//!   the language flip between two answers the commit policy compares. An identification made on
//!   a window with too little speech ([`LanguageLock`]) is used for that window only: a moment of
//!   speech, or none, is a poor basis for a language the whole session then keeps.
//!   [`FamilyDecoder::end_session`] drops the lock.
//!
//! A window that carries AlignAtt state ([`DecodeRequest::alignatt`], `[live.redecode.whisper]
//! commit_policy = "align_att"`) is decoded greedily under that policy instead
//! ([`super::alignatt`]): no text prompt (the policy conditions on its own context and forced
//! tokens), and the answer carries what the policy kept.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use ot_engine_asr::{
    AlignAttRequest, AsrBackend, AsrOptions, Family, LanguageIdentifier, ModelHold, PcmSource,
    VadOptions,
};

use super::backend_windows::{
    JobSource, WindowJob, WindowPcm, decoded, failed, primary_language, run_windows, seconds_of,
};
use super::decoder::{DecodeRequest, Decoded, FamilyDecoder};
use crate::error::LiveError;
use crate::protocol::LiveEngineKind;

/// The longest prompt, in characters (`prompt_chars = 200`).
pub const MAX_PROMPT_CHARS: usize = 200;

/// The beam of a live decode: whisper_streaming's `beam_size=5` at its pin. T6 measures it
/// against greedy; the backend's lane is as wide as batch needs, so it is always available.
const LIVE_BEAM: u32 = 5;

/// When an `auto` session's identified language is kept for the rest of the session.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LanguageLock {
    min_voiced_s: f64,
}

impl LanguageLock {
    /// Locks an identification made on a window holding at least `seconds` of speech.
    #[must_use]
    pub const fn after_voiced(seconds: f64) -> Self {
        Self {
            min_voiced_s: seconds,
        }
    }

    fn keeps(self, voiced_s: f64) -> bool {
        voiced_s >= self.min_voiced_s
    }
}

/// The Whisper model a decode runs on and its language identification, asked at every decode
/// and identification: the engine's chosen offline model, so live captions follow the model
/// choice of the app without a restart and never hold a second Whisper model.
pub type WhisperPick =
    Arc<dyn Fn() -> (Arc<dyn AsrBackend>, Arc<dyn LanguageIdentifier>) + Send + Sync>;

/// Whisper on the engine's Whisper backend.
pub struct WhisperDecoder {
    pick: WhisperPick,
    jobs: JobSource,
    model: String,
    max_batch: usize,
    lock: LanguageLock,
    locked: Mutex<HashMap<String, String>>,
}

impl std::fmt::Debug for WhisperDecoder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WhisperDecoder")
            .field("model", &self.model)
            .field("max_batch", &self.max_batch)
            .finish_non_exhaustive()
    }
}

impl WhisperDecoder {
    /// Wraps `backend`; `identifier` is the same model's language identification and
    /// `max_batch` the most windows one `decode` takes (the family's `live_open_max_batch`);
    /// `lock` says which identifications are kept.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the backend is not a Whisper model.
    pub fn new(
        backend: Arc<dyn AsrBackend>,
        identifier: Arc<dyn LanguageIdentifier>,
        jobs: JobSource,
        max_batch: usize,
        lock: LanguageLock,
    ) -> Result<Self, LiveError> {
        let pick: WhisperPick = Arc::new(move || (Arc::clone(&backend), Arc::clone(&identifier)));
        Self::following(pick, jobs, max_batch, lock)
    }

    /// As [`Self::new`] on the model `pick` names at each decode (the engine's chosen model).
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the model `pick` names now is not a Whisper model.
    pub fn following(
        pick: WhisperPick,
        jobs: JobSource,
        max_batch: usize,
        lock: LanguageLock,
    ) -> Result<Self, LiveError> {
        let (backend, _) = pick();
        let d = backend.descriptor();
        if d.family != Family::Whisper {
            return Err(LiveError::Failed(format!(
                "{} is not a Whisper model",
                d.engine_id
            )));
        }
        let model = d.engine_id.clone();
        Ok(Self {
            pick,
            jobs,
            model,
            max_batch: max_batch.max(1),
            lock,
            locked: Mutex::default(),
        })
    }

    fn locked(&self) -> MutexGuard<'_, HashMap<String, String>> {
        self.locked.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The language the session decodes in: the one it asked for, or for `auto` the one locked
    /// by an earlier identification, else a fresh one (locked only if the window had enough
    /// speech).
    fn language(&self, req: &DecodeRequest<'_>) -> Result<String, LiveError> {
        if req.language != "auto" {
            return Ok(primary_language(req.language));
        }
        if let Some(code) = self.locked().get(req.session_uuid) {
            return Ok(code.clone());
        }
        let code = self.identify(req.samples)?;
        if self.lock.keeps(req.voiced_s) {
            self.locked()
                .insert(req.session_uuid.to_owned(), code.clone());
        }
        Ok(code)
    }

    /// Identifies the language of one window, as a job of its own bounded by the window deadline
    /// as a decode is: the identifier answers by the job's deadline ([`LanguageIdentifier`]), and
    /// once it has returned the job is cancelled, so a detection still queued on the card when the
    /// identifier gave up is dropped instead of run for nobody.
    fn identify(&self, samples: &[i16]) -> Result<String, LiveError> {
        let ctx = (self.jobs)(seconds_of(samples))?;
        let pcm = WindowPcm::new(samples);
        let spec = pcm.spec();
        let (_, identifier) = (self.pick)();
        let detected = identifier.detect(&ctx, PcmSource::Host(&pcm), &[spec]);
        ctx.cancel.cancel();
        let scores = detected.map_err(|e| failed(&e))?;
        scores
            .into_iter()
            .next()
            .and_then(|s| s.into_iter().next())
            .map(|s| s.code)
            .ok_or_else(|| LiveError::Failed("the language identification had no answer".into()))
    }

    fn options(language: String, prompt: &str, alignatt: Option<&AlignAttRequest>) -> AsrOptions {
        if let Some(state) = alignatt {
            return AsrOptions {
                language: Some(language),
                // The reference's default: `--beams 1`, the greedy decoder.
                beam: 1,
                vad: VadOptions {
                    enabled: false,
                    ..VadOptions::default()
                },
                alignatt: Some(state.clone()),
                ..AsrOptions::default()
            };
        }
        let prompt = bounded_prompt(prompt);
        AsrOptions {
            language: Some(language),
            beam: LIVE_BEAM,
            // The endpointer already decided what is speech; the window is decoded whole.
            vad: VadOptions {
                enabled: false,
                ..VadOptions::default()
            },
            initial_prompt: (!prompt.is_empty()).then(|| prompt.to_owned()),
            ..AsrOptions::default()
        }
    }
}

/// The newest [`MAX_PROMPT_CHARS`] characters of `prompt`. The cut may fall inside a word: a
/// language written without spaces has no word boundary to cut at, and the model reads a partial
/// first token as it reads any other.
fn bounded_prompt(prompt: &str) -> &str {
    let chars = prompt.chars().count();
    let start = chars.saturating_sub(MAX_PROMPT_CHARS);
    prompt
        .char_indices()
        .nth(start)
        .map_or("", |(at, _)| &prompt[at..])
}

impl FamilyDecoder for WhisperDecoder {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Whisper
    }

    fn model(&self) -> &str {
        &self.model
    }

    fn word_separator(&self) -> &'static str {
        ""
    }

    fn max_batch(&self) -> usize {
        self.max_batch
    }

    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        let mut answers: Vec<Result<Decoded, LiveError>> = batch
            .iter()
            .map(|_| Err(LiveError::Failed("the window was not decoded".to_owned())))
            .collect();
        let mut windows = Vec::with_capacity(batch.len());
        let mut at = Vec::with_capacity(batch.len());
        for (i, req) in batch.iter().enumerate() {
            match self.language(req) {
                Ok(language) => {
                    windows.push(WindowJob {
                        samples: req.samples,
                        opts: Self::options(language, req.prompt, req.alignatt),
                    });
                    at.push(i);
                }
                Err(e) => answers[i] = Err(e),
            }
        }
        let (backend, _) = (self.pick)();
        let results = run_windows(&*backend, &self.jobs, &windows);
        for (i, result) in at.into_iter().zip(results) {
            answers[i] = result.map(|r| Decoded {
                alignatt: r.alignatt,
                ..decoded(r.segments.as_slice(), str::to_owned)
            });
        }
        answers
    }

    fn end_session(&self, session_uuid: &str) {
        self.locked().remove(session_uuid);
    }

    fn hold(&self) -> Result<Option<ModelHold>, LiveError> {
        (self.pick)()
            .0
            .hold()
            .map_err(|e| LiveError::Failed(format!("the Whisper model cannot be held: {e}")))
    }
}
