//! The live ASR seam and the `auto` engine resolution.
//!
//! One [`LiveAsr`] per engine kind, shared by all its sessions; it owns an OS thread (GPU work
//! never runs on a tokio worker) and each [`AsrSession`] hands it ticks over a bounded channel.
//! `on_audio` and `on_stop` are called from the session task and must not block. The streaming
//! engine ([`streaming`]) and the re-decode engines (`redecode.rs`, `parakeet.rs`, `whisper.rs`)
//! implement it; their model launches enter the
//! model runners as class `Live`, above every batch class.

pub mod agreement;
pub mod alignatt;
pub mod backend_windows;
pub mod decoder;
pub mod locales;
pub mod oldest;
pub mod parakeet;
pub mod redecode;
pub mod speech;
pub mod stream_trigger;
pub mod stream_words;
pub mod streaming;
pub mod whisper;
pub mod window;

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::protocol::{Captions, CommitPolicy, LatencyClass, LiveEngineKind};
use crate::ring::PcmRing;
use crate::sink::EventSink;
use crate::slots::SlotLease;

/// What the `ready` event says about an engine.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AsrInfo {
    /// The model id.
    pub model: String,
    /// The engine's tick, ms.
    pub tick_ms: u32,
    /// How it commits words.
    pub commit_policy: CommitPolicy,
    /// Expected latency.
    pub latency_class: LatencyClass,
}

/// What a session's ASR needs.
#[derive(Debug, Clone)]
pub struct AsrSessionCfg {
    /// The live session uuid.
    pub session_uuid: String,
    /// BCP-47 language or `auto`.
    pub language: String,
    /// Look-ahead the client accepts, ms.
    pub lookahead_ms: u32,
    /// Encoder frames of lookahead the streaming engine runs the session at; `None` for its
    /// configured value. The re-decode engines ignore it.
    pub lookahead: Option<u32>,
    /// When `after_session`, no `partial` or `final` is emitted.
    pub captions: Captions,
    /// The deployment's chosen offline Whisper model (the token's `wm`): the model a Whisper
    /// session decodes on and the one the streaming model leaves room for; `None` for the
    /// engine's slot model.
    pub whisper_model: Option<String>,
    /// The deployment's chosen Parakeet model when files run on Parakeet (the token's `pm`; empty
    /// for the engine's default one): a Parakeet session keeps it on the card. `None` when
    /// Whisper is the only file model.
    pub parakeet_model: Option<String>,
    /// Where events go.
    pub sink: EventSink,
    /// The session's ring.
    pub ring: Arc<PcmRing>,
}

/// What a session asks of an engine before it opens, for [`LiveAsr::has_room_for`].
#[derive(Debug, Clone, Copy)]
pub struct RoomAsk<'a> {
    /// BCP-47 language or `auto`.
    pub language: &'a str,
    /// Encoder frames of lookahead (`start.lookahead`); `None` for the engine's default.
    pub lookahead: Option<u32>,
    /// The deployment's chosen offline models (the token's `wm` and `pm`, as engine model ids):
    /// the streaming model has room only beside them.
    pub chosen: &'a [String],
}

/// A live ASR engine kind.
pub trait LiveAsr: Send + Sync {
    /// Which kind.
    fn kind(&self) -> LiveEngineKind;
    /// What `ready` reports.
    fn info(&self) -> AsrInfo;
    /// What `ready` reports for a session opened with `cfg` (the streaming engine's tick follows
    /// the session's lookahead); [`Self::info`] for an engine whose answer is the same for every
    /// session.
    fn session_info(&self, _cfg: &AsrSessionCfg) -> AsrInfo {
        self.info()
    }
    /// Whether the engine transcribes `language` (a BCP-47 tag, or `auto` for language
    /// identification). An engine that is not usable now (licence not accepted) serves none.
    fn serves(&self, language: &str) -> bool;
    /// Whether the engine's model has room on the card now (loaded, or loadable without waiting
    /// for work in flight). The slot table offers the kind's slots only while it has
    /// ([`crate::slots::SlotTable::gate`]); an engine on the shared offline models always has.
    fn has_room(&self) -> bool {
        true
    }
    /// Whether the model a session asking `ask` would open on has room on the card now: for the
    /// streaming engine the model of the session's own set and lookahead, beside the chosen
    /// offline model. A session is placed on the kind only then ([`Self::has_room`] is the
    /// kind's room for any session, what its slots are offered on).
    fn has_room_for(&self, _ask: &RoomAsk<'_>) -> bool {
        self.has_room()
    }
    /// The engine as [`std::any::Any`], for a server that extends it while it runs (the streaming
    /// engine takes a model set installed after start); `None` for one that never changes.
    fn as_any(&self) -> Option<&dyn std::any::Any> {
        None
    }
    /// Whether the engine runs a session that asks for `lookahead` encoder frames
    /// (`start.lookahead`); an engine that ignores the lookahead runs every one.
    fn offers_lookahead(&self, _lookahead: u32) -> bool {
        true
    }
    /// Opens a session on the slot `lease`.
    ///
    /// # Errors
    ///
    /// [`LiveError`] when the engine cannot serve the session (model not loaded, no VRAM).
    fn open(
        &self,
        cfg: &AsrSessionCfg,
        lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError>;
}

/// One session on a live ASR engine.
pub trait AsrSession: Send {
    /// New audio is in the ring up to `now`. Must not block.
    fn on_audio(&mut self, ring: &PcmRing, now: SessionTime);
    /// The session is stopping: flush and emit the last `final`s. Must not block; the flush may
    /// finish later, and [`Self::stopped`] says when.
    fn on_stop(&mut self);
    /// Resolves once every event [`Self::on_stop`] set going has been sent to the sink, so the
    /// session's `ended` is the last event. Immediate when nothing is pending. The caller bounds
    /// the wait.
    fn stopped(&mut self) -> StopFlush {
        Box::pin(std::future::ready(()))
    }
    /// Resolves once the session's model is on the card, or with why it will not be: the session
    /// opener waits for it before `ready`, and a session whose model did not load is moved to
    /// another engine instead of dropping its audio. Immediate for a model that is always there.
    /// Bounded by the model's load wait (`admission.load_wait_s`).
    fn loaded(&mut self) -> LoadWait {
        Box::pin(std::future::ready(Ok(())))
    }
}

/// The wait [`AsrSession::stopped`] returns.
pub(crate) type StopFlush = Pin<Box<dyn Future<Output = ()> + Send>>;

/// The wait [`AsrSession::loaded`] returns.
pub type LoadWait = Pin<Box<dyn Future<Output = Result<(), LiveError>> + Send>>;

/// The languages an engine transcribes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LanguageCover {
    codes: Option<Vec<String>>,
    auto: bool,
}

impl LanguageCover {
    /// Every language, and `auto` (Whisper: it identifies the language itself).
    #[must_use]
    pub const fn every() -> Self {
        Self {
            codes: None,
            auto: true,
        }
    }

    /// Exactly these primary language codes (`de`, `fr`); never `auto`.
    #[must_use]
    pub fn only<I: IntoIterator<Item = S>, S: Into<String>>(codes: I) -> Self {
        Self {
            codes: Some(codes.into_iter().map(|c| c.into().to_lowercase()).collect()),
            auto: false,
        }
    }

    /// Whether `language` is covered; a region subtag (`pt-BR`) is ignored.
    #[must_use]
    pub fn covers(&self, language: &str) -> bool {
        if language == "auto" {
            return self.auto;
        }
        let primary = language
            .split('-')
            .next()
            .unwrap_or(language)
            .to_lowercase();
        self.codes.as_ref().is_none_or(|c| c.contains(&primary))
    }
}

/// Why no engine could be resolved.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub(crate) enum ResolveError {
    /// The token does not allow the engine asked for.
    #[error("the token does not allow the engine")]
    NotAllowed,
    /// The engine asked for cannot serve the language; refused, never swapped for another.
    #[error("the engine cannot serve the language")]
    EngineLanguage,
    /// No installed engine the token allows covers the language.
    #[error("no engine serves the language")]
    NoEngine,
    /// An engine would serve the session but has no free slot.
    #[error("no free slot")]
    NoSlot,
}

/// The `auto` table: the engine for a session language, given which
/// engines are usable for it. `serves(kind)` is true when the engine is installed, accepted and
/// covers the language.
///
/// | Session language | Result |
/// |---|---|
/// | explicit, the streaming model serves it | `nvidia_streaming` |
/// | explicit, Parakeet serves it | `parakeet` |
/// | explicit, otherwise | `whisper` |
/// | `auto` | `whisper`; its identification runs once and locks the language |
///
/// `None` when no engine serves the language: the session is diarization only.
#[must_use]
pub(crate) fn resolve_auto(
    language: &str,
    serves: impl Fn(LiveEngineKind) -> bool,
) -> Option<(LiveEngineKind, &'static str)> {
    let rows: &[(LiveEngineKind, &str)] = if language == "auto" {
        &[(LiveEngineKind::Whisper, "auto_language_whisper")]
    } else {
        &[
            (LiveEngineKind::NvidiaStreaming, "streaming_serves_language"),
            (LiveEngineKind::Parakeet, "parakeet_serves_language"),
            (LiveEngineKind::Whisper, "whisper_serves_language"),
        ]
    };
    rows.iter()
        .find(|(kind, _)| serves(*kind))
        .map(|(kind, reason)| (*kind, *reason))
}

/// Resolves the engine a session runs on: the one asked for, if the token allows it and it
/// serves the language, else [`resolve_auto`] over the engines the token allows. `has_slot`
/// says whether a slot of that kind is free and its model has room for the session. A session
/// that asked for the streaming engine when it has none runs on the first of `fallback` (the
/// chosen offline models' kinds: Parakeet then Whisper for a Parakeet deployment, Whisper else)
/// that the token allows, serves the language and has a slot, as the API places it
/// (`streaming_no_room`). Returns the kind and the reason `ready.engine_reason` reports.
///
/// # Errors
///
/// [`ResolveError`]: the token refuses the engine, the engine cannot serve the language, no
/// engine serves it, or the engine that would serve it is full.
pub(crate) fn resolve(
    asked: Option<LiveEngineKind>,
    language: &str,
    (allowed, fallback): (&[LiveEngineKind], &[LiveEngineKind]),
    serves: impl Fn(LiveEngineKind) -> bool,
    has_slot: impl Fn(LiveEngineKind) -> bool,
) -> Result<(LiveEngineKind, &'static str), ResolveError> {
    match asked {
        Some(kind) if !allowed.contains(&kind) => Err(ResolveError::NotAllowed),
        Some(kind) if !serves(kind) => Err(ResolveError::EngineLanguage),
        Some(LiveEngineKind::NvidiaStreaming) if !has_slot(LiveEngineKind::NvidiaStreaming) => {
            fallback
                .iter()
                .copied()
                .find(|k| allowed.contains(k) && serves(*k) && has_slot(*k))
                .map(|k| (k, "streaming_no_room"))
                .ok_or(ResolveError::NoSlot)
        }
        Some(kind) if !has_slot(kind) => Err(ResolveError::NoSlot),
        Some(kind) => Ok((kind, "requested")),
        None => {
            let usable = |k: LiveEngineKind| allowed.contains(&k) && serves(k);
            if resolve_auto(language, usable).is_none() {
                return Err(ResolveError::NoEngine);
            }
            resolve_auto(language, |k| usable(k) && has_slot(k)).ok_or(ResolveError::NoSlot)
        }
    }
}

#[cfg(test)]
mod tests {
    use LiveEngineKind::{NvidiaStreaming, Parakeet, Whisper};

    use super::*;

    const ALL: [LiveEngineKind; 3] = [NvidiaStreaming, Parakeet, Whisper];

    fn parakeet_v3() -> LanguageCover {
        LanguageCover::only(["en", "de", "fr", "es"])
    }

    fn serves_with(streaming: bool) -> impl Fn(LiveEngineKind, &str) -> bool {
        move |kind, lang| match kind {
            NvidiaStreaming => streaming && LanguageCover::only(["en"]).covers(lang),
            Parakeet => parakeet_v3().covers(lang),
            Whisper => LanguageCover::every().covers(lang),
        }
    }

    fn pick(lang: &str, streaming: bool) -> Result<(LiveEngineKind, &'static str), ResolveError> {
        let serves = serves_with(streaming);
        resolve(
            None,
            lang,
            (&ALL, &[Whisper]),
            |k| serves(k, lang),
            |_| true,
        )
    }

    #[test]
    fn every_row_of_the_auto_table() {
        assert_eq!(pick("en", true).map(|r| r.0), Ok(NvidiaStreaming));
        assert_eq!(pick("en", false).map(|r| r.0), Ok(Parakeet));
        assert_eq!(pick("de", true).map(|r| r.0), Ok(Parakeet));
        assert_eq!(pick("ja", true).map(|r| r.0), Ok(Whisper));
        assert_eq!(pick("auto", true).map(|r| r.0), Ok(Whisper));
        assert_eq!(pick("pt-BR", false).map(|r| r.0), Ok(Whisper));
        assert_eq!(pick("fr-CA", false).map(|r| r.0), Ok(Parakeet));
    }

    #[test]
    fn no_installed_engine_for_the_language_is_no_engine() {
        let serves = |k, lang: &str| k == Parakeet && parakeet_v3().covers(lang);
        let r = resolve(
            None,
            "ja",
            (&ALL, &[Whisper]),
            |k| serves(k, "ja"),
            |_| true,
        );
        assert_eq!(r, Err(ResolveError::NoEngine));
        // `auto` needs Whisper's identification; Parakeet alone cannot serve it.
        let r = resolve(
            None,
            "auto",
            (&ALL, &[Whisper]),
            |k| serves(k, "auto"),
            |_| true,
        );
        assert_eq!(r, Err(ResolveError::NoEngine));
    }

    #[test]
    fn an_explicit_engine_that_cannot_serve_the_language_is_refused_not_swapped() {
        let serves = serves_with(true);
        let r = resolve(
            Some(Parakeet),
            "ja",
            (&ALL, &[Whisper]),
            |k| serves(k, "ja"),
            |_| true,
        );
        assert_eq!(r, Err(ResolveError::EngineLanguage));
        let r = resolve(
            Some(Whisper),
            "ja",
            (&[Parakeet], &[Whisper]),
            |k| serves(k, "ja"),
            |_| true,
        );
        assert_eq!(r, Err(ResolveError::NotAllowed));
        let r = resolve(
            Some(Whisper),
            "ja",
            (&ALL, &[Whisper]),
            |k| serves(k, "ja"),
            |_| true,
        );
        assert_eq!(r, Ok((Whisper, "requested")));
    }

    #[test]
    fn auto_falls_to_the_next_engine_with_a_free_slot_and_reports_a_full_one() {
        let serves = serves_with(true);
        let no_streaming_slot = |k| k != NvidiaStreaming;
        let r = resolve(
            None,
            "en",
            (&ALL, &[Whisper]),
            |k| serves(k, "en"),
            no_streaming_slot,
        );
        assert_eq!(r.map(|r| r.0), Ok(Parakeet));
        let r = resolve(
            None,
            "auto",
            (&ALL, &[Whisper]),
            |k| serves(k, "auto"),
            |_| false,
        );
        assert_eq!(r, Err(ResolveError::NoSlot));
    }

    /// Owner ruling 2026-12-21: the streaming model only when it has room beside the chosen
    /// offline model; a session that asked for it without that room runs on Whisper, not `busy`.
    #[test]
    fn a_requested_streaming_engine_without_room_runs_on_whisper_when_allowed() {
        let serves = serves_with(true);
        let no_streaming = |k| k != NvidiaStreaming;
        let r = resolve(
            Some(NvidiaStreaming),
            "en",
            (&ALL, &[Whisper]),
            |k| serves(k, "en"),
            no_streaming,
        );
        assert_eq!(r, Ok((Whisper, "streaming_no_room")));
        let r = resolve(
            Some(NvidiaStreaming),
            "en",
            (&[NvidiaStreaming], &[Whisper]),
            |k| serves(k, "en"),
            no_streaming,
        );
        assert_eq!(r, Err(ResolveError::NoSlot), "the token allows no Whisper");
        let r = resolve(
            Some(NvidiaStreaming),
            "en",
            (&ALL, &[Whisper]),
            |k| serves(k, "en"),
            |_| false,
        );
        assert_eq!(r, Err(ResolveError::NoSlot), "Whisper has no slot either");
    }

    /// On a Parakeet deployment the chosen offline model is Parakeet: a streaming session without
    /// room re-decodes on it where it serves the language, and on Whisper where it does not.
    #[test]
    fn a_parakeet_deployment_falls_back_to_parakeet_first() {
        let serves = serves_with(true);
        let no_streaming = |k| k != NvidiaStreaming;
        let parakeet_first = [Parakeet, Whisper];
        let en = resolve(
            Some(NvidiaStreaming),
            "en",
            (&ALL, &parakeet_first),
            |k| serves(k, "en"),
            no_streaming,
        );
        assert_eq!(en, Ok((Parakeet, "streaming_no_room")));
        let serves_ja = |k| k == NvidiaStreaming || k == Whisper;
        let ja = resolve(
            Some(NvidiaStreaming),
            "ja",
            (&ALL, &parakeet_first),
            serves_ja,
            no_streaming,
        );
        assert_eq!(ja, Ok((Whisper, "streaming_no_room")));
    }

    #[test]
    fn language_cover_ignores_region_and_case() {
        let c = LanguageCover::only(["DE"]);
        assert!(c.covers("de-AT") && c.covers("DE"));
        assert!(!c.covers("auto") && !c.covers("en"));
        assert!(LanguageCover::every().covers("auto"));
    }
}
