//! A live session through the served engine, in process and on loopback. The socket protocol is
//! ot-engine-live's to test; this proves the server assembles the parts: a registered recogniser
//! source (a fake Whisper backend and a scripted Silero VAD pool) becomes a re-decode engine
//! (`live_asr`), `[live]` mounts `/v1/live` (`live::mount`), and a session runs end to end.
//!
//! - audio streamed in real time comes back as partial and final words, and `stop` ends the
//!   session normally;
//! - with every Whisper slot held, the next session is refused `busy` (`live_slots`), close 1013;
//! - a session whose voice activity model cannot be loaded runs without ASR (`degraded`), while
//!   the session that holds the pool's model keeps transcribing.
//!
//! The `jti` store is in memory ([`Components::live_jti`]): no Redis runs here. Docs:
//! <https://docs.rs/tokio-tungstenite/0.29.0/tokio_tungstenite/fn.connect_async.html>.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use futures_util::{SinkExt, StreamExt};
use ot_engine_asr::testing::{FakeBackend, word_per_second};
use ot_engine_asr::{AsrError, LanguageIdentifier, LanguageScore, PcmSource, WindowSpec};
use ot_engine_config::LiveCommitPolicy;
use ot_engine_core::JobCtx;
use ot_engine_live::auth::LiveClaims;
use ot_engine_live::protocol::{AudioHeader, Captions, IdentityDisplay, LiveEngineKind};
use ot_engine_live::testing::{MemJti, TestKey};
use ot_engine_server::asr::{VadPool, VadSource};
use ot_engine_server::live_asr::LiveAsrSource;
use ot_engine_server::routes::Components;
use ot_engine_vad::testing::ScriptedVad;
use ot_engine_vad::{VadError, VadModel};
use serde_json::Value;
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::http::HeaderValue;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

type Ws = WebSocketStream<MaybeTlsStream<TcpStream>>;

const ORIGIN: &str = "http://localhost:5173";
const START: &str = r#"{"type":"start","v":1,"language":"en","engine":"auto","lookahead_ms":160,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40}"#;
/// Samples of one 40 ms frame at 16 kHz.
const FRAME: u64 = 640;

/// Language identification is not reached: every session here names its language.
struct NoIdentification;

impl LanguageIdentifier for NoIdentification {
    fn detect(
        &self,
        _ctx: &JobCtx,
        _pcm: PcmSource<'_>,
        probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
        Ok(probes.iter().map(|_| Vec::new()).collect())
    }
}

/// Loads `left` models that hear speech in every frame, then fails as a missing model file does.
struct Silero(AtomicUsize);

impl VadSource for Silero {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        if self
            .0
            .fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| n.checked_sub(1))
            .is_err()
        {
            return Err(VadError::Runtime("the Silero model file is missing".into()));
        }
        Ok(Box::new(ScriptedVad::new(vec![0.9; 100_000])))
    }
}

struct Live {
    engine: common::Engine,
    key: TestKey,
    engine_name: String,
    _keys: tempfile::TempDir,
}

/// An engine serving `whisper_slots` live Whisper sessions over a VAD pool that can load
/// `vad_models` models (the pool loads the first at start), committing words by the shipped
/// policy.
async fn serve_live(whisper_slots: u32, vad_models: usize) -> Live {
    serve_live_with(None, whisper_slots, vad_models).await
}

/// As [`serve_live`], committing by `policy` instead of the shipped one when it is given.
async fn serve_live_with(
    policy: Option<LiveCommitPolicy>,
    whisper_slots: u32,
    vad_models: usize,
) -> Live {
    let keys = tempfile::tempdir().unwrap();
    let key = TestKey::new("k1", 7);
    key.write_public(keys.path()).unwrap();
    let mut s = common::settings();
    let live = &mut s.config.live;
    live.max_redecode_sessions.whisper = whisper_slots;
    if let Some(policy) = policy {
        live.redecode.whisper.commit_policy = policy;
    }
    live.keys_dir = keys.path().to_string_lossy().into_owned();
    live.allowed_origins = vec![ORIGIN.to_owned()];
    // Nothing listens on port 1: heartbeats, the session report and the revocation listener fail
    // at once and are logged, which a live session survives.
    live.control_url = "http://127.0.0.1:1".to_owned();
    live.redis_url = "redis://127.0.0.1:1/0".to_owned();
    let engine_name = live.engine_name.clone();
    let source = LiveAsrSource {
        backend: Arc::new(FakeBackend::new(
            Arc::new(word_per_second),
            8,
            Duration::ZERO,
        )),
        identifier: Arc::new(NoIdentification),
        vad: Arc::new(VadPool::new(Box::new(Silero(AtomicUsize::new(vad_models))), 4).unwrap()),
    };
    let engine = common::start_with(s, move |c: &mut Components| {
        c.live_asr.push(source);
        c.live_jti = Some(Arc::new(MemJti::default()));
    })
    .await;
    Live {
        engine,
        key,
        engine_name,
        _keys: keys,
    }
}

fn now_s() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

/// A Whisper session's token for this engine, as the API mints it.
fn claims(engine_name: &str) -> LiveClaims {
    let now = now_s();
    LiveClaims {
        iss: "opentranscribe-api".to_owned(),
        aud: "ot-engine-live".to_owned(),
        sub: "user-1".to_owned(),
        sid: uuid::Uuid::new_v4().to_string(),
        fid: "file-1".to_owned(),
        eng: engine_name.to_owned(),
        org: None,
        jti: uuid::Uuid::new_v4().to_string(),
        iat: now,
        nbf: now,
        exp: now + 60,
        lang: "en".to_owned(),
        engs: vec![LiveEngineKind::Whisper],
        max_s: 60,
        vp: false,
        idp: IdentityDisplay::SuggestionOnly,
        txt: Captions::Live,
        fk: "fk".to_owned(),
    }
}

/// Opens a session and sends `start`.
async fn open(live: &Live) -> Ws {
    let mut req = format!("ws://{}/v1/live", live.engine.http)
        .into_client_request()
        .unwrap();
    let token = live.key.sign(&claims(&live.engine_name)).unwrap();
    let headers = req.headers_mut();
    headers.insert("origin", HeaderValue::from_static(ORIGIN));
    headers.insert(
        "sec-websocket-protocol",
        HeaderValue::from_str(&format!("ot-live.v1, ot-live.token.{token}")).unwrap(),
    );
    let (mut ws, _) = tokio_tungstenite::connect_async(req).await.unwrap();
    ws.send(Message::Text(START.into())).await.unwrap();
    ws
}

/// The next event, or the close code.
async fn next(ws: &mut Ws) -> Result<Value, Option<u16>> {
    loop {
        let msg = tokio::time::timeout(Duration::from_secs(10), ws.next())
            .await
            .expect("no frame within 10 s");
        match msg {
            Some(Ok(Message::Text(t))) => return Ok(serde_json::from_str(t.as_str()).unwrap()),
            Some(Ok(Message::Close(f))) => return Err(f.map(|f| u16::from(f.code))),
            Some(Ok(_)) => {}
            Some(Err(_)) | None => return Err(None),
        }
    }
}

/// Every event until the close, and its code.
async fn until_close(ws: &mut Ws) -> (Option<u16>, Vec<Value>) {
    let mut seen = Vec::new();
    loop {
        match next(ws).await {
            Ok(v) => seen.push(v),
            Err(code) => return (code, seen),
        }
    }
}

/// Streams `frames` 40 ms frames of audio at real time.
async fn speak(ws: &mut Ws, frames: u64) {
    let mut tick = tokio::time::interval(Duration::from_millis(40));
    for k in 0..frames {
        tick.tick().await;
        let mut f = AudioHeader {
            first_sample_index: k * FRAME,
            send_unix_us: 0,
        }
        .encode()
        .to_vec();
        f.extend(vec![0_u8; 2 * FRAME as usize]);
        ws.send(Message::Binary(f.into())).await.unwrap();
    }
}

async fn stop(ws: &mut Ws) -> (Option<u16>, Vec<Value>) {
    ws.send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    until_close(ws).await
}

fn kinds(events: &[Value]) -> Vec<&str> {
    events.iter().filter_map(|e| e["type"].as_str()).collect()
}

/// Streams a session of audio through an engine committing by `policy`, and returns what it saw.
async fn stream_session(policy: Option<LiveCommitPolicy>) -> (Option<u16>, Vec<Value>) {
    let live = serve_live_with(policy, 1, 4).await;
    let mut ws = open(&live).await;
    let ready = next(&mut ws).await.unwrap();
    assert_eq!(
        (ready["type"].as_str(), ready["engine"].as_str()),
        (Some("ready"), Some("whisper")),
        "{ready}"
    );
    speak(&mut ws, 100).await;
    stop(&mut ws).await
}

fn assert_ended_on_stop(code: Option<u16>, events: &[Value]) {
    assert!(!kinds(events).contains(&"degraded"), "{events:?}");
    assert_eq!(code, Some(1000));
    assert_eq!(
        events.last().unwrap()["reason"],
        "client_stop",
        "{events:?}"
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn a_local_agreement_session_streams_partial_and_final_words_and_ends_on_stop() {
    let (code, events) = stream_session(Some(LiveCommitPolicy::LocalAgreement)).await;
    let seen = kinds(&events);
    assert!(seen.contains(&"partial"), "{seen:?}");
    assert!(seen.contains(&"final"), "{seen:?}");
    assert_ended_on_stop(code, &events);
}

/// AlignAtt, the shipped policy, commits each answer's words at once: no tail is left to show as
/// a partial.
#[tokio::test(flavor = "multi_thread")]
async fn an_align_att_session_streams_final_words_at_once_and_ends_on_stop() {
    let (code, events) = stream_session(None).await;
    let seen = kinds(&events);
    assert!(seen.contains(&"final"), "{seen:?}");
    assert!(!seen.contains(&"partial"), "{seen:?}");
    assert_ended_on_stop(code, &events);
}

#[tokio::test(flavor = "multi_thread")]
async fn with_every_whisper_slot_held_the_next_session_is_refused_busy() {
    let live = serve_live(1, 4).await;
    let mut first = open(&live).await;
    assert_eq!(next(&mut first).await.unwrap()["type"], "ready");
    let mut second = open(&live).await;
    let (code, events) = until_close(&mut second).await;
    assert_eq!(events[0]["type"], "busy", "{events:?}");
    assert_eq!(events[0]["reason"], "live_slots", "{events:?}");
    assert_eq!(code, Some(1013));
    let (code, _) = stop(&mut first).await;
    assert_eq!(code, Some(1000), "the admitted session is unaffected");
}

#[tokio::test(flavor = "multi_thread")]
async fn a_session_without_a_voice_activity_model_degrades_alone() {
    // One model: the first session leases it, the second finds the pool empty and the file gone.
    let live = serve_live(2, 1).await;
    let mut first = open(&live).await;
    assert_eq!(next(&mut first).await.unwrap()["engine"], "whisper");
    let mut second = open(&live).await;
    let ready = next(&mut second).await.unwrap();
    assert_eq!(
        (ready["type"].as_str(), &ready["engine"]),
        (Some("ready"), &Value::Null),
        "{ready}"
    );
    let degraded = next(&mut second).await.unwrap();
    assert_eq!(
        (degraded["type"].as_str(), degraded["what"].as_str()),
        (Some("degraded"), Some("no_engine_for_language")),
        "{degraded}"
    );
    speak(&mut first, 100).await;
    let (code, events) = stop(&mut first).await;
    assert!(kinds(&events).contains(&"final"), "{events:?}");
    assert_eq!(code, Some(1000));
    let (code, events) = stop(&mut second).await;
    assert!(!kinds(&events).contains(&"final"), "{events:?}");
    assert_eq!(code, Some(1000));
}
