//! The live ASR seam (§3.7) and the `auto` engine resolution.
//!
//! One [`LiveAsr`] per engine kind, shared by all its sessions; it owns an OS thread (GPU work
//! never runs on a tokio worker) and each [`AsrSession`] hands it ticks over a bounded channel.
//! `on_audio` and `on_stop` are called from the session task and must not block. L4-B1
//! (`streaming.rs`) and L4-B2 (`redecode.rs`, `parakeet.rs`, `whisper.rs`) implement it; their model launches enter the
//! model runners as class `Live`, above every batch class.

pub mod agreement;
pub mod decoder;
pub mod oldest;
pub mod parakeet;
pub mod redecode;
pub mod window;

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
    /// When `after_session`, no `partial` or `final` is emitted.
    pub captions: Captions,
    /// Where events go.
    pub sink: EventSink,
    /// The session's ring.
    pub ring: Arc<PcmRing>,
}

/// A live ASR engine kind.
pub trait LiveAsr: Send + Sync {
    /// Which kind.
    fn kind(&self) -> LiveEngineKind;
    /// What `ready` reports.
    fn info(&self) -> AsrInfo;
    /// Whether the engine transcribes `language` (a BCP-47 tag, or `auto` for language
    /// identification). An engine that is not usable now (licence not accepted) serves none.
    fn serves(&self, language: &str) -> bool;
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
    /// The session is stopping: flush and emit the last `final`s.
    fn on_stop(&mut self);
}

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

/// The order `auto` tries engines in, lowest latency first.
pub const AUTO_ORDER: [LiveEngineKind; 3] = [
    LiveEngineKind::NvidiaStreaming,
    LiveEngineKind::Parakeet,
    LiveEngineKind::Whisper,
];

/// Resolves the engine a session runs on: the one asked for, if the token allows it, else
/// for `auto` the first of [`AUTO_ORDER`] the token allows and `has_slot` accepts. Returns the
/// kind and the reason `ready.engine_reason` reports.
#[must_use]
pub fn resolve(
    asked: Option<LiveEngineKind>,
    allowed: &[LiveEngineKind],
    has_slot: impl Fn(LiveEngineKind) -> bool,
) -> Option<(LiveEngineKind, &'static str)> {
    match asked {
        Some(kind) => allowed.contains(&kind).then_some((kind, "requested")),
        None => AUTO_ORDER
            .into_iter()
            .find(|k| allowed.contains(k) && has_slot(*k))
            .map(|k| (k, "auto")),
    }
}
