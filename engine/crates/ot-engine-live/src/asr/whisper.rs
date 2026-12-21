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
//! - **Model.** A session runs on the model it names when it opens
//!   ([`FamilyDecoder::open_session`]: the deployment's chosen offline model, the token's `wm`), the
//!   one it holds on the card, identifies its language on and reports in `ready`; one batch may
//!   hold windows of sessions on different models, each decoded on its own.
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

/// The Whisper model and its language identification for the model a session names (the
/// deployment's chosen offline model, the token's `wm`): that model when the engine serves it, else
/// the engine's slot model, which `None` names. Asked once per session, when it opens, so live
/// captions run on the model the app chose without a restart and never on a second Whisper model.
pub type WhisperPick =
    Arc<dyn Fn(Option<&str>) -> (Arc<dyn AsrBackend>, Arc<dyn LanguageIdentifier>) + Send + Sync>;

/// The model one session runs on and the language it locked.
#[derive(Clone)]
struct Session {
    backend: Arc<dyn AsrBackend>,
    identifier: Arc<dyn LanguageIdentifier>,
    language: Option<String>,
}

/// Whisper on the engine's Whisper backend.
pub struct WhisperDecoder {
    pick: WhisperPick,
    jobs: JobSource,
    model: String,
    max_batch: usize,
    lock: LanguageLock,
    sessions: Mutex<HashMap<String, Session>>,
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
        let pick: WhisperPick = Arc::new(move |_| (Arc::clone(&backend), Arc::clone(&identifier)));
        Self::following(pick, jobs, max_batch, lock)
    }

    /// As [`Self::new`], each session on the model `pick` gives for the model it names.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the engine's own model (`pick(None)`) is not a Whisper model.
    pub fn following(
        pick: WhisperPick,
        jobs: JobSource,
        max_batch: usize,
        lock: LanguageLock,
    ) -> Result<Self, LiveError> {
        let (backend, _) = pick(None);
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
            sessions: Mutex::default(),
        })
    }

    fn sessions(&self) -> MutexGuard<'_, HashMap<String, Session>> {
        self.sessions.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The model `model` names, refused when it is not a Whisper model.
    fn picked(&self, model: Option<&str>) -> Result<Session, LiveError> {
        let (backend, identifier) = (self.pick)(model);
        let d = backend.descriptor();
        if d.family != Family::Whisper {
            return Err(LiveError::Failed(format!(
                "{} is not a Whisper model",
                d.engine_id
            )));
        }
        Ok(Session {
            backend,
            identifier,
            language: None,
        })
    }

    /// The session `uuid` as it opened; a window of a session that never opened runs on the
    /// engine's own model.
    fn session(&self, uuid: &str) -> Result<Session, LiveError> {
        if let Some(s) = self.sessions().get(uuid) {
            return Ok(s.clone());
        }
        let s = self.picked(None)?;
        Ok(self.sessions().entry(uuid.to_owned()).or_insert(s).clone())
    }

    /// The language the session decodes in: the one it asked for, or for `auto` the one locked
    /// by an earlier identification, else a fresh one (locked only if the window had enough
    /// speech).
    fn language(&self, req: &DecodeRequest<'_>, session: &Session) -> Result<String, LiveError> {
        if req.language != "auto" {
            return Ok(primary_language(req.language));
        }
        if let Some(code) = &session.language {
            return Ok(code.clone());
        }
        let code = self.identify(&*session.identifier, req.samples)?;
        if self.lock.keeps(req.voiced_s)
            && let Some(s) = self.sessions().get_mut(req.session_uuid)
        {
            s.language = Some(code.clone());
        }
        Ok(code)
    }

    /// Identifies the language of one window, as a job of its own bounded by the window deadline
    /// as a decode is: the identifier answers by the job's deadline ([`LanguageIdentifier`]), and
    /// once it has returned the job is cancelled, so a detection still queued on the card when the
    /// identifier gave up is dropped instead of run for nobody.
    fn identify(
        &self,
        identifier: &dyn LanguageIdentifier,
        samples: &[i16],
    ) -> Result<String, LiveError> {
        let ctx = (self.jobs)(seconds_of(samples))?;
        let pcm = WindowPcm::new(samples);
        let spec = pcm.spec();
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

/// The windows of one batch that one model decodes, in batch order, and their places in it.
struct ModelRun<'a> {
    backend: Arc<dyn AsrBackend>,
    windows: Vec<WindowJob<'a>>,
    at: Vec<usize>,
}

/// Keeps `backend`'s model on the card while the guard lives.
fn held(backend: &dyn AsrBackend) -> Result<Option<ModelHold>, LiveError> {
    backend
        .hold()
        .map_err(|e| LiveError::Failed(format!("the Whisper model cannot be held: {e}")))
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
        let mut runs: Vec<ModelRun<'_>> = Vec::new();
        for (i, req) in batch.iter().enumerate() {
            let session = match self.session(req.session_uuid) {
                Ok(s) => s,
                Err(e) => {
                    answers[i] = Err(e);
                    continue;
                }
            };
            let language = match self.language(req, &session) {
                Ok(language) => language,
                Err(e) => {
                    answers[i] = Err(e);
                    continue;
                }
            };
            let window = WindowJob {
                samples: req.samples,
                opts: Self::options(language, req.prompt, req.alignatt),
            };
            let id = &session.backend.descriptor().engine_id;
            match runs
                .iter_mut()
                .find(|r| r.backend.descriptor().engine_id == *id)
            {
                Some(run) => {
                    run.windows.push(window);
                    run.at.push(i);
                }
                None => runs.push(ModelRun {
                    backend: session.backend,
                    windows: vec![window],
                    at: vec![i],
                }),
            }
        }
        for run in runs {
            let results = run_windows(&*run.backend, &self.jobs, &run.windows);
            for (i, result) in run.at.into_iter().zip(results) {
                answers[i] = result.map(|r| Decoded {
                    alignatt: r.alignatt,
                    ..decoded(r.segments.as_slice(), str::to_owned)
                });
            }
        }
        answers
    }

    fn end_session(&self, session_uuid: &str) {
        self.sessions().remove(session_uuid);
    }

    /// The engine's own model ([`FamilyDecoder::open_session`] holds a session's).
    fn hold(&self) -> Result<Option<ModelHold>, LiveError> {
        held(&*self.picked(None)?.backend)
    }

    fn open_session(
        &self,
        session_uuid: &str,
        model: Option<&str>,
    ) -> Result<Option<ModelHold>, LiveError> {
        let session = self.picked(model)?;
        if model.is_some() {
            // The token names the deployment's chosen model: the card keeps it when idle.
            session.backend.keep();
        }
        let hold = held(&*session.backend)?;
        self.sessions().insert(session_uuid.to_owned(), session);
        Ok(hold)
    }

    fn session_model(&self, model: Option<&str>) -> String {
        (self.pick)(model).0.descriptor().engine_id.clone()
    }
}
