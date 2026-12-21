//! A session placed on the streaming engine whose model has no room beside the chosen offline
//! model, or does not load, runs on Whisper instead of losing its captions (owner ruling
//! 2026-12-21), and `ready` names the engine and model that actually run it.

use std::sync::Arc;

use futures_util::SinkExt;
use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr, LoadWait, RoomAsk};
use ot_engine_live::auth::LiveClaims;
use ot_engine_live::clock::SessionTime;
use ot_engine_live::error::LiveError;
use ot_engine_live::parts::LiveParts;
use ot_engine_live::protocol::{CommitPolicy, LatencyClass, LiveEngineKind};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::slots::SlotLease;
use tokio_tungstenite::tungstenite::Message;

use crate::common::{claims, serve_kinds, settings};
use crate::ws::{connect, next};

const START: &str = r#"{"type":"start","v":1,"language":"de","engine":"nvidia_streaming","lookahead_ms":160,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40}"#;

/// The streaming engine: room for English sessions only (another set's model), and a model that
/// never loads when `loads` is false.
struct Streaming {
    loads: bool,
}

struct StreamingSession(bool);

impl LiveAsr for Streaming {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::NvidiaStreaming
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "streaming".into(),
            tick_ms: 160,
            commit_policy: CommitPolicy::Streaming,
            latency_class: LatencyClass::Low,
        }
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn has_room_for(&self, ask: &RoomAsk<'_>) -> bool {
        self.loads || ask.language == "en"
    }
    fn open(
        &self,
        _cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Ok(Box::new(StreamingSession(self.loads)))
    }
}

impl AsrSession for StreamingSession {
    fn on_audio(&mut self, _ring: &PcmRing, _now: SessionTime) {}
    fn on_stop(&mut self) {}
    fn loaded(&mut self) -> LoadWait {
        let loads = self.0;
        Box::pin(async move {
            if loads {
                Ok(())
            } else {
                Err(LiveError::Failed("no room on the card".into()))
            }
        })
    }
}

/// Whisper, reporting the model the session names.
struct Whisper;

struct Quiet;

impl LiveAsr for Whisper {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Whisper
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "slot".into(),
            tick_ms: 500,
            commit_policy: CommitPolicy::LocalAgreement2,
            latency_class: LatencyClass::High,
        }
    }
    fn session_info(&self, cfg: &AsrSessionCfg) -> AsrInfo {
        AsrInfo {
            model: cfg.whisper_model.clone().unwrap_or_default(),
            ..self.info()
        }
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn open(
        &self,
        _cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Ok(Box::new(Quiet))
    }
}

impl AsrSession for Quiet {
    fn on_audio(&mut self, _ring: &PcmRing, _now: SessionTime) {}
    fn on_stop(&mut self) {}
}

async fn ready_for(streaming: Arc<dyn LiveAsr>) -> (serde_json::Value, crate::common::Harness) {
    let parts = LiveParts {
        asr: vec![streaming, Arc::new(Whisper)],
        ..LiveParts::default()
    };
    let slots = [
        (LiveEngineKind::NvidiaStreaming, 1),
        (LiveEngineKind::Whisper, 1),
    ];
    let h = serve_kinds(&slots, parts, settings(), (false, None)).await;
    let token = LiveClaims {
        engs: vec![LiveEngineKind::NvidiaStreaming, LiveEngineKind::Whisper],
        wm: Some("whisper-small".into()),
        ..claims()
    };
    let mut ws = connect(&h, &token).await;
    ws.send(Message::Text(START.into())).await.unwrap();
    let ready = next(&mut ws).await.unwrap();
    (ready, h)
}

/// A streaming model with room that loads runs the session.
#[tokio::test]
async fn a_streaming_session_whose_model_loads_runs_on_it() {
    let (ready, _h) = ready_for(Arc::new(Streaming { loads: true })).await;
    assert_eq!(ready["engine"], "nvidia_streaming", "{ready}");
    assert_eq!(ready["engine_reason"], "requested");
}

/// The session's own model (the German set's) has no room, though the kind's slots are offered
/// for the English set's: it runs on the chosen Whisper model, not `busy` and not silent.
#[tokio::test]
async fn a_streaming_session_without_room_for_its_own_model_runs_on_the_chosen_whisper() {
    let (ready, h) = ready_for(Arc::new(Streaming { loads: false })).await;
    assert_eq!(ready["type"], "ready", "{ready}");
    assert_eq!(ready["engine"], "whisper", "{ready}");
    assert_eq!(ready["engine_reason"], "streaming_no_room");
    assert_eq!(ready["model"], "whisper-small");
    assert_eq!(h.svc.slots.free(LiveEngineKind::NvidiaStreaming), 1);
}

/// The model had room at the placement but did not load (its room was taken meanwhile): the
/// session moves to the chosen Whisper model before `ready`, and gives the streaming slot back.
#[tokio::test]
async fn a_streaming_session_whose_model_does_not_load_runs_on_the_chosen_whisper() {
    let (ready, h) = ready_for(Arc::new(NoLoad(Streaming { loads: false }))).await;
    assert_eq!(ready["engine"], "whisper", "{ready}");
    assert_eq!(ready["engine_reason"], "streaming_load_failed");
    assert_eq!(ready["model"], "whisper-small");
    assert_eq!(h.svc.slots.free(LiveEngineKind::NvidiaStreaming), 1);
    assert_eq!(h.svc.slots.free(LiveEngineKind::Whisper), 0);
}

/// A streaming engine that says it has room but whose model does not load.
struct NoLoad(Streaming);

impl LiveAsr for NoLoad {
    fn kind(&self) -> LiveEngineKind {
        self.0.kind()
    }
    fn info(&self) -> AsrInfo {
        self.0.info()
    }
    fn serves(&self, language: &str) -> bool {
        self.0.serves(language)
    }
    fn open(
        &self,
        cfg: &AsrSessionCfg,
        lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        self.0.open(cfg, lease)
    }
}

/// A Parakeet re-decode engine that serves English.
struct Parakeet;

impl LiveAsr for Parakeet {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "parakeet-default".into(),
            tick_ms: 500,
            commit_policy: CommitPolicy::LocalAgreement2,
            latency_class: LatencyClass::Medium,
        }
    }
    fn serves(&self, language: &str) -> bool {
        language == "en"
    }
    fn open(
        &self,
        _cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Ok(Box::new(Quiet))
    }
}

/// A streaming engine with no room that records the chosen models it was asked to leave room for.
#[derive(Default)]
struct Recording(std::sync::Mutex<Vec<Vec<String>>>);

impl LiveAsr for Recording {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::NvidiaStreaming
    }
    fn info(&self) -> AsrInfo {
        Streaming { loads: false }.info()
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn has_room_for(&self, ask: &RoomAsk<'_>) -> bool {
        self.0
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .push(ask.chosen.to_vec());
        false
    }
    fn open(
        &self,
        _cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Err(LiveError::Failed("no room".into()))
    }
}

/// On a Parakeet deployment (`pm` in the token, empty for the engine's default Parakeet model) a
/// streaming session without room re-decodes on Parakeet where it serves the language, Whisper
/// otherwise; the streaming model was asked for room beside both chosen models, the default
/// Parakeet one by its id.
#[tokio::test]
async fn a_parakeet_deployment_falls_back_to_parakeet_and_keeps_room_for_it() {
    let streaming = Arc::new(Recording::default());
    let parts = LiveParts {
        asr: vec![
            Arc::clone(&streaming) as Arc<dyn LiveAsr>,
            Arc::new(Parakeet),
            Arc::new(Whisper),
        ],
        ..LiveParts::default()
    };
    let slots = [
        (LiveEngineKind::NvidiaStreaming, 1),
        (LiveEngineKind::Parakeet, 1),
        (LiveEngineKind::Whisper, 1),
    ];
    let h = serve_kinds(&slots, parts, settings(), (false, None)).await;
    let token = LiveClaims {
        engs: vec![
            LiveEngineKind::NvidiaStreaming,
            LiveEngineKind::Parakeet,
            LiveEngineKind::Whisper,
        ],
        wm: Some("whisper-small".into()),
        pm: Some(String::new()),
        ..claims()
    };
    for (language, engine) in [("en", "parakeet"), ("de", "whisper")] {
        let token = LiveClaims {
            jti: format!("jti-{language}"),
            sid: format!("sid-{language}"),
            ..token.clone()
        };
        let mut ws = connect(&h, &token).await;
        let start = START.replace(r#""language":"de""#, &format!(r#""language":"{language}""#));
        ws.send(Message::Text(start.into())).await.unwrap();
        let ready = next(&mut ws).await.unwrap();
        assert_eq!(ready["engine"], engine, "{language}: {ready}");
        assert_eq!(ready["engine_reason"], "streaming_no_room");
    }
    let asked = streaming
        .0
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    assert!(
        asked
            .iter()
            .all(|c| *c == ["whisper-small".to_owned(), "parakeet-default".to_owned()]),
        "{asked:?}"
    );
}
