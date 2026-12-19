//! The `/v1/live` socket end to end on loopback (§4.4 `ws`, `slots`, `session`).

use std::sync::Arc;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use ot_engine_live::asr::{AsrInfo, AsrSession, AsrSessionCfg, LiveAsr};
use ot_engine_live::auth::LiveClaims;
use ot_engine_live::clock::SessionTime;
use ot_engine_live::error::LiveError;
use ot_engine_live::parts::{Archive, ArchiveCfg, ArchiveOutcome, ArchiveSession, LiveParts};
use ot_engine_live::protocol::{
    AudioHeader, BusyReason, CommitPolicy, LatencyClass, LiveEngineKind, ServerEvent, Word,
};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::SlotLease;
use serde_json::Value;
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::http::{HeaderValue, StatusCode};
use tokio_tungstenite::tungstenite::{Error as WsError, Message};
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

use ot_engine_live::service::SessionAdmission;

use crate::common::{Harness, ORIGIN, claims, serve, serve_with, settings};

pub(crate) type Ws = WebSocketStream<MaybeTlsStream<TcpStream>>;

const START: &str = r#"{"type":"start","v":1,"language":"en","engine":"auto","lookahead_ms":160,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40}"#;

async fn connect_with(
    h: &Harness,
    path: &str,
    origin: Option<&str>,
    token: &str,
) -> Result<Ws, StatusCode> {
    connect_via_proxy(h, path, origin, token, &[]).await
}

/// Like `connect_with`, plus the headers a reverse proxy would add (`X-Forwarded-Proto`).
async fn connect_via_proxy(
    h: &Harness,
    path: &str,
    origin: Option<&str>,
    token: &str,
    proxy_headers: &[(&'static str, &str)],
) -> Result<Ws, StatusCode> {
    let mut req = format!("ws://{}{path}", h.addr)
        .into_client_request()
        .unwrap();
    let headers = req.headers_mut();
    for (name, value) in proxy_headers {
        headers.insert(*name, HeaderValue::from_str(value).unwrap());
    }
    if let Some(o) = origin {
        headers.insert("origin", HeaderValue::from_str(o).unwrap());
    }
    let protocols = format!("ot-live.v1, ot-live.token.{token}");
    headers.insert(
        "sec-websocket-protocol",
        HeaderValue::from_str(&protocols).unwrap(),
    );
    match tokio_tungstenite::connect_async(req).await {
        Ok((ws, resp)) => {
            assert_eq!(resp.headers()["sec-websocket-protocol"], "ot-live.v1");
            Ok(ws)
        }
        Err(WsError::Http(resp)) => Err(resp.status()),
        Err(e) => panic!("connect failed: {e}"),
    }
}

pub(crate) async fn connect(h: &Harness, c: &LiveClaims) -> Ws {
    connect_with(h, "/v1/live", Some(ORIGIN), &h.key.sign(c).unwrap())
        .await
        .unwrap()
}

/// Sends `frames` frames built by `frame`, never faster than real time (40 ms of waiting each),
/// and collects every event until a speaker suggestion arrives; returns the events and it.
pub(crate) async fn until_suggestion(
    ws: &mut Ws,
    frames: u64,
    frame: impl Fn(u64) -> Message,
) -> (Vec<Value>, Option<Value>) {
    let mut seen: Vec<Value> = Vec::new();
    let mut suggestion = None;
    for n in 0..frames {
        ws.send(frame(n)).await.unwrap();
        while let Ok(Some(Ok(Message::Text(t)))) =
            tokio::time::timeout(Duration::from_millis(40), ws.next()).await
        {
            let v: Value = serde_json::from_str(t.as_str()).unwrap();
            if v["type"] == "speaker_suggestion" {
                suggestion = Some(v.clone());
            }
            seen.push(v);
        }
        if suggestion.is_some() {
            break;
        }
    }
    (seen, suggestion)
}

/// The next server event, skipping Pings; `Err(code)` when the socket closed.
pub(crate) async fn next(ws: &mut Ws) -> Result<Value, Option<u16>> {
    loop {
        let msg = tokio::time::timeout(Duration::from_secs(5), ws.next())
            .await
            .expect("no frame within 5 s");
        match msg {
            Some(Ok(Message::Text(t))) => return Ok(serde_json::from_str(t.as_str()).unwrap()),
            Some(Ok(Message::Close(f))) => return Err(f.map(|f| u16::from(f.code))),
            Some(Ok(_)) => {}
            Some(Err(_)) | None => return Err(None),
        }
    }
}

/// Reads until the close; returns its code and the events seen.
pub(crate) async fn close_code(ws: &mut Ws) -> (Option<u16>, Vec<Value>) {
    let mut seen = Vec::new();
    loop {
        match next(ws).await {
            Ok(v) => seen.push(v),
            Err(code) => return (code, seen),
        }
    }
}

pub(crate) fn audio(first: u64, payload_bytes: usize) -> Message {
    let mut f = AudioHeader {
        first_sample_index: first,
        send_unix_us: 0,
    }
    .encode()
    .to_vec();
    f.extend(vec![0_u8; payload_bytes]);
    Message::Binary(f.into())
}

pub(crate) async fn started(h: &Harness, c: &LiveClaims) -> Ws {
    let mut ws = connect(h, c).await;
    ws.send(Message::Text(START.into())).await.unwrap();
    let ready = next(&mut ws).await.unwrap();
    assert_eq!(ready["type"], "ready", "{ready}");
    ws
}

#[tokio::test]
async fn a_token_query_parameter_is_refused_before_upgrade() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let token = h.key.sign(&claims()).unwrap();
    let got = connect_with(&h, &format!("/v1/live?token={token}"), Some(ORIGIN), &token).await;
    assert_eq!(got.err(), Some(StatusCode::BAD_REQUEST));
}

#[tokio::test]
async fn a_disallowed_or_missing_origin_is_refused_before_upgrade() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let token = h.key.sign(&claims()).unwrap();
    for origin in [Some("https://evil.example"), None] {
        let got = connect_with(&h, "/v1/live", origin, &token).await;
        assert_eq!(got.err(), Some(StatusCode::FORBIDDEN));
    }
}

#[tokio::test]
async fn the_origin_the_page_was_served_from_is_allowed_without_a_list_entry() {
    let h = serve(2, LiveParts::default(), settings(), false).await;
    let host = h.addr.to_string();
    let same = format!("http://{host}");
    let token = h.key.sign(&claims()).unwrap();
    // Host is the test client's own address, scheme defaults to http.
    let got = connect_with(&h, "/v1/live", Some(&same), &token).await;
    assert!(got.is_ok(), "same origin over http: {:?}", got.err());
    // Behind TLS the proxy says so; the same Host under https is then the origin.
    let secure = format!("https://{host}");
    let token = h.key.sign(&claims()).unwrap();
    let got = connect_via_proxy(
        &h,
        "/v1/live",
        Some(&secure),
        &token,
        &[("x-forwarded-proto", "https")],
    )
    .await;
    assert!(got.is_ok(), "same origin over https: {:?}", got.err());
}

#[tokio::test]
async fn a_look_alike_origin_is_refused() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let host = h.addr.to_string();
    let token = h.key.sign(&claims()).unwrap();
    for origin in [
        // right host, scheme the page was not served under
        format!("https://{host}"),
        // the host as a prefix of another
        format!("http://{host}.evil.example"),
        format!("http://evil.example/{host}"),
    ] {
        let got = connect_with(&h, "/v1/live", Some(&origin), &token).await;
        assert_eq!(got.err(), Some(StatusCode::FORBIDDEN), "{origin}");
    }
}

#[tokio::test]
async fn a_bad_or_replayed_token_closes_4003() {
    let h = serve(2, LiveParts::default(), settings(), false).await;
    let mut ws = connect_with(&h, "/v1/live", Some(ORIGIN), "not.a.token")
        .await
        .unwrap();
    assert_eq!(close_code(&mut ws).await.0, Some(4003));
    let c = claims();
    let token = h.key.sign(&c).unwrap();
    let first = connect_with(&h, "/v1/live", Some(ORIGIN), &token)
        .await
        .unwrap();
    let mut again = connect_with(&h, "/v1/live", Some(ORIGIN), &token)
        .await
        .unwrap();
    assert_eq!(close_code(&mut again).await.0, Some(4003));
    drop(first);
}

#[tokio::test]
async fn no_start_in_time_closes_4408() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let mut ws = connect(&h, &claims()).await;
    assert_eq!(close_code(&mut ws).await.0, Some(4408));
}

#[tokio::test]
async fn an_oversized_audio_payload_closes_4413() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    ws.send(audio(0, 7_000)).await.unwrap();
    assert_eq!(close_code(&mut ws).await.0, Some(4413));
}

#[tokio::test]
async fn an_unknown_json_field_closes_4400() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    ws.send(Message::Text(r#"{"type":"stop","now":true}"#.into()))
        .await
        .unwrap();
    assert_eq!(close_code(&mut ws).await.0, Some(4400));
}

#[tokio::test]
async fn with_every_slot_held_a_session_gets_busy_then_1013_and_the_slot_frees_on_end() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let mut first = started(&h, &claims()).await;
    let mut second = connect(&h, &claims()).await;
    second.send(Message::Text(START.into())).await.unwrap();
    let (code, events) = close_code(&mut second).await;
    assert_eq!(code, Some(1013));
    assert_eq!(events[0]["type"], "busy");
    assert_eq!(events[0]["reason"], "live_slots");
    first
        .send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    let (code, events) = close_code(&mut first).await;
    assert_eq!(code, Some(1000));
    assert_eq!(events.last().unwrap()["reason"], "client_stop");
    assert_eq!(h.svc.slots.free(LiveEngineKind::Parakeet), 1);
}

/// Refuses every session for want of VRAM.
struct NoVram;

#[async_trait::async_trait]
impl SessionAdmission for NoVram {
    async fn admit(&self) -> Result<Box<dyn Send + Sync>, BusyReason> {
        Err(BusyReason::Vram)
    }
}

#[tokio::test]
async fn a_session_the_vram_cap_refuses_gets_busy_vram_and_holds_no_slot() {
    let h = serve_with(
        1,
        LiveParts::default(),
        settings(),
        false,
        Some(Arc::new(NoVram)),
    )
    .await;
    let mut ws = connect(&h, &claims()).await;
    ws.send(Message::Text(START.into())).await.unwrap();
    let (code, events) = close_code(&mut ws).await;
    assert_eq!(code, Some(1013));
    assert_eq!(events[0]["type"], "busy");
    assert_eq!(events[0]["reason"], "vram");
    assert_eq!(h.svc.slots.free(LiveEngineKind::Parakeet), 1);
}

#[tokio::test]
async fn audio_and_clock_flow_and_stop_ends_client_stop() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let c = claims();
    let mut ws = started(&h, &c).await;
    // No ASR part is loaded for Parakeet: the session runs diarization-only and says so.
    assert_eq!(
        next(&mut ws).await.unwrap()["what"],
        "no_engine_for_language"
    );
    ws.send(Message::Text(r#"{"type":"clock","t0_us":1}"#.into()))
        .await
        .unwrap();
    let clock = next(&mut ws).await.unwrap();
    assert_eq!(
        (clock["type"].as_str(), clock["t0_us"].as_u64()),
        (Some("clock"), Some(1))
    );
    ws.send(audio(0, 640)).await.unwrap();
    ws.send(audio(320, 640)).await.unwrap();
    ws.send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    let (code, events) = close_code(&mut ws).await;
    let ended = events.last().unwrap();
    assert_eq!(code, Some(1000));
    assert_eq!(ended["reason"], "client_stop");
    assert_eq!(ended["file_uuid"], "file-1");
    assert!((ended["duration_s"].as_f64().unwrap() - 0.04).abs() < 1e-9);
}

#[tokio::test]
async fn audio_out_of_sequence_closes_4400_and_faster_than_real_time_closes_4429() {
    let h = serve(2, LiveParts::default(), settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    ws.send(audio(320, 640)).await.unwrap();
    assert_eq!(close_code(&mut ws).await.0, Some(4400));
    let mut ws = started(&h, &claims()).await;
    // The ring holds 2 s; 3 s of audio sent at once is beyond real time plus the ring.
    for k in 0..16 {
        if ws.send(audio(k * 3_200, 6_400)).await.is_err() {
            break;
        }
    }
    assert_eq!(close_code(&mut ws).await.0, Some(4429));
}

#[tokio::test]
async fn max_s_ends_the_session_max_duration() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let mut c = claims();
    c.max_s = 1;
    let mut ws = started(&h, &c).await;
    let (code, events) = close_code(&mut ws).await;
    assert_eq!(code, Some(1000));
    assert_eq!(events.last().unwrap()["reason"], "max_duration");
}

#[tokio::test]
async fn a_live_control_revocation_closes_4004() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let c = claims();
    let mut ws = started(&h, &c).await;
    let msg = format!(r#"{{"v":1,"sub":"{}"}}"#, c.sub);
    assert_eq!(h.svc.revocations.apply(msg.as_bytes()), 1);
    let (code, events) = close_code(&mut ws).await;
    assert_eq!(code, Some(4004));
    assert_eq!(events.last().unwrap()["reason"], "revoked");
}

#[tokio::test]
async fn a_heartbeat_the_api_refuses_closes_4004() {
    let mut s = settings();
    s.heartbeat_every = Duration::from_millis(100);
    let h = serve(1, LiveParts::default(), s, true).await;
    let mut ws = started(&h, &claims()).await;
    assert_eq!(close_code(&mut ws).await.0, Some(4004));
    assert!(*h.control.beats.lock().unwrap() >= 1);
}

/// An ASR part that answers every tick with a burst of large `final`s.
struct Flood;

struct FloodSession(EventSink);

impl LiveAsr for Flood {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "flood".into(),
            tick_ms: 40,
            commit_policy: CommitPolicy::LocalAgreement2,
            latency_class: LatencyClass::Medium,
        }
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn open(
        &self,
        cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Ok(Box::new(FloodSession(cfg.sink.clone())))
    }
}

impl AsrSession for FloodSession {
    fn on_audio(&mut self, _ring: &PcmRing, now: SessionTime) {
        let w = Word {
            w: "x".repeat(16 * 1024),
            start: 0.0,
            end: 0.1,
            conf: 1.0,
            speaker: None,
        };
        for i in 0..64 {
            let e = ServerEvent::Final {
                utt: i,
                idx: 0,
                words: vec![w.clone()],
                speaker: None,
                eou: false,
            };
            self.0.emit(e, now);
        }
    }
    fn on_stop(&mut self) {}
}

#[tokio::test]
async fn a_client_that_stops_reading_is_dropped_and_its_slot_freed() {
    let parts = LiveParts {
        asr: vec![Arc::new(Flood)],
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    // Never read again: 64 MiB of finals cannot fit in loopback socket buffers.
    for k in 0..64 {
        if ws.send(audio(k * 320, 640)).await.is_err() {
            break;
        }
    }
    let freed = async {
        while h.svc.slots.free(LiveEngineKind::Parakeet) == 0 {
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    };
    tokio::time::timeout(Duration::from_secs(10), freed)
        .await
        .expect("the stalled session was not ended");
}

#[tokio::test]
async fn a_client_that_answers_no_ping_is_dropped() {
    let mut s = settings();
    s.ping_every = Duration::from_millis(100);
    let h = serve(1, LiveParts::default(), s, false).await;
    // Read `ready`, then never again: tungstenite answers a Ping only while it reads.
    let ws = started(&h, &claims()).await;
    let freed = async {
        while h.svc.slots.free(LiveEngineKind::Parakeet) == 0 {
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    };
    tokio::time::timeout(Duration::from_secs(3), freed)
        .await
        .expect("a client without Pongs kept its slot");
    drop(ws);
}

/// A Parakeet part that transcribes English only; no session reaches `open` in the tests that
/// use it.
struct EnglishOnly;

impl LiveAsr for EnglishOnly {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "english-only".into(),
            tick_ms: 40,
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
        Err(LiveError::Failed("not opened in this test".into()))
    }
}

fn start_for(language: &str, engine: &str) -> String {
    START
        .replace(r#""language":"en""#, &format!(r#""language":"{language}""#))
        .replace(r#""engine":"auto""#, &format!(r#""engine":"{engine}""#))
}

#[tokio::test]
async fn an_explicit_engine_that_cannot_serve_the_language_is_refused_on_the_socket() {
    let parts = LiveParts {
        asr: vec![Arc::new(EnglishOnly)],
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = connect(&h, &claims()).await;
    ws.send(Message::Text(start_for("de", "parakeet").into()))
        .await
        .unwrap();
    let (code, events) = close_code(&mut ws).await;
    assert_eq!(code, Some(4400), "{events:?}");
    let error = events.first().expect("an error event first");
    assert_eq!(error["type"], "error", "{events:?}");
    assert_eq!(error["code"], "engine_language");
    assert_eq!(error["fatal"], true);
    assert!(
        events.iter().all(|e| e["type"] != "ready"),
        "no session was opened on another engine: {events:?}"
    );
    assert_eq!(
        h.svc.slots.free(LiveEngineKind::Parakeet),
        1,
        "no slot held"
    );
}

/// Waits for the one `SessionEnded` the harness's control records.
async fn ended_reports(h: &Harness) -> Vec<(String, ot_engine_live::control::SessionEnd)> {
    for _ in 0..100 {
        if !h.control.ended.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    h.control.ended.lock().unwrap().clone()
}

#[tokio::test]
async fn a_refusal_before_the_session_opens_is_reported_to_the_api_as_ended() {
    let parts = LiveParts {
        asr: vec![Arc::new(EnglishOnly)],
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = connect(&h, &claims()).await;
    ws.send(Message::Text(start_for("de", "parakeet").into()))
        .await
        .unwrap();
    close_code(&mut ws).await;

    let ended = ended_reports(&h).await;

    assert_eq!(ended.len(), 1, "the API learns the session never opened");
    let (_, end) = &ended[0];
    assert_eq!(end.reason.as_str(), "client_lost");
    assert_eq!(end.archive, ArchiveOutcome::none());
    assert!(end.tail.is_empty());
}

/// A graceful drain waits on the server's tracker: the end report of a session that just
/// ended is delivered before the wait returns, even when the API answers slowly.
#[tokio::test]
async fn the_drain_waits_for_the_end_report_of_a_session() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    *h.control.end_delay.lock().unwrap() = Duration::from_millis(800);
    let mut ws = started(&h, &claims()).await;
    ws.send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    assert_eq!(close_code(&mut ws).await.0, Some(1000));

    h.svc.tasks.close();
    tokio::time::timeout(Duration::from_secs(10), h.svc.tasks.wait())
        .await
        .unwrap();

    let ended = h.control.ended.lock().unwrap().clone();
    assert_eq!(
        ended.len(),
        1,
        "the drain returned before the end report went out"
    );
    assert_eq!(ended[0].1.reason.as_str(), "client_stop");
}

#[tokio::test]
async fn a_busy_refusal_is_reported_to_the_api_as_ended_too() {
    let h = serve(1, LiveParts::default(), settings(), false).await;
    let _first = started(&h, &claims()).await;
    let mut second = connect(&h, &claims()).await;
    second.send(Message::Text(START.into())).await.unwrap();
    assert_eq!(close_code(&mut second).await.0, Some(1013));

    assert_eq!(ended_reports(&h).await.len(), 1);
}

/// An engine whose model runs only at a lookahead of 6 frames, the way a streaming model set runs
/// only at the lookaheads it was trained with; no session reaches `open`.
struct SixFramesOnly;

impl LiveAsr for SixFramesOnly {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn info(&self) -> AsrInfo {
        EnglishOnly.info()
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn offers_lookahead(&self, lookahead: u32) -> bool {
        lookahead == 6
    }
    fn open(
        &self,
        _cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Err(LiveError::Failed("not opened in this test".into()))
    }
}

#[tokio::test]
async fn a_lookahead_the_engines_model_does_not_run_at_is_refused_on_the_socket() {
    let parts = LiveParts {
        asr: vec![Arc::new(SixFramesOnly)],
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = connect(&h, &claims()).await;
    // 3 is a lookahead the protocol knows (another model set's), so `start` itself is well formed.
    let start =
        start_for("en", "parakeet").replace(r#""frame_ms":40"#, r#""frame_ms":40,"lookahead":3"#);
    ws.send(Message::Text(start.into())).await.unwrap();
    let (code, events) = close_code(&mut ws).await;
    assert_eq!(code, Some(4400), "{events:?}");
    let error = events.first().expect("an error event first");
    assert_eq!(error["code"], "lookahead", "{events:?}");
    assert_eq!(error["fatal"], true);
    assert!(events.iter().all(|e| e["type"] != "ready"), "{events:?}");
    assert_eq!(
        h.svc.slots.free(LiveEngineKind::Parakeet),
        1,
        "no slot held"
    );
}

#[tokio::test]
async fn the_same_language_on_auto_runs_diarization_only_instead_of_being_refused() {
    let parts = LiveParts {
        asr: vec![Arc::new(EnglishOnly)],
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let mut ws = connect(&h, &claims()).await;
    ws.send(Message::Text(start_for("de", "auto").into()))
        .await
        .unwrap();
    let ready = next(&mut ws).await.unwrap();
    assert_eq!(ready["type"], "ready", "{ready}");
    assert_eq!(ready["engine_reason"], "no_engine_for_language");
    let degraded = next(&mut ws).await.unwrap();
    assert_eq!(degraded["what"], "no_engine_for_language");
}

struct OneFinal;
struct OneFinalSession(EventSink, bool);

impl LiveAsr for OneFinal {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: "one-final".into(),
            tick_ms: 40,
            commit_policy: CommitPolicy::LocalAgreement2,
            latency_class: LatencyClass::Medium,
        }
    }
    fn serves(&self, _language: &str) -> bool {
        true
    }
    fn open(
        &self,
        cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        Ok(Box::new(OneFinalSession(cfg.sink.clone(), false)))
    }
}

impl AsrSession for OneFinalSession {
    fn on_audio(&mut self, _ring: &PcmRing, now: SessionTime) {
        if std::mem::replace(&mut self.1, true) {
            return;
        }
        let word = |w: &str, start, end| Word {
            w: w.into(),
            start,
            end,
            conf: 0.9,
            speaker: None,
        };
        self.0.emit(
            ServerEvent::Final {
                utt: 0,
                idx: 0,
                words: vec![word("hello", 0.0, 0.2), word("world", 0.2, 0.4)],
                speaker: Some(3),
                eou: true,
            },
            now,
        );
    }
    fn on_stop(&mut self) {}
}

struct FakeArchive;
struct FakeArchiveSession;

impl Archive for FakeArchive {
    fn open(&self, cfg: &ArchiveCfg) -> Result<Box<dyn ArchiveSession>, LiveError> {
        assert_eq!(cfg.file_uuid, "file-1");
        Ok(Box::new(FakeArchiveSession))
    }
}

impl ArchiveSession for FakeArchiveSession {
    fn on_frame(&mut self, _first_sample: u64, _samples: &[i16]) {}
    fn abort(self: Box<Self>) -> std::pin::Pin<Box<dyn Future<Output = ()> + Send>> {
        Box::pin(async {})
    }
    fn finish(self: Box<Self>) -> std::pin::Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>> {
        Box::pin(async {
            ArchiveOutcome {
                object_prefix: "live-parts/file-1/".into(),
                total_samples: 640,
                segments: 1,
                pcm_sha256: "ab".repeat(32),
                holes: Vec::new(),
                complete: true,
            }
        })
    }
}

async fn run_one_session(parts: LiveParts) -> Harness {
    let h = serve(1, parts, settings(), false).await;
    let mut ws = started(&h, &claims()).await;
    ws.send(audio(0, 640)).await.unwrap();
    ws.send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    close_code(&mut ws).await;
    for _ in 0..100 {
        if !h.control.ended.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    h
}

#[tokio::test]
async fn a_finished_session_reports_its_tail_and_archive_once() {
    let parts = LiveParts {
        asr: vec![Arc::new(OneFinal)],
        archive: Some(Arc::new(FakeArchive)),
        ..LiveParts::default()
    };
    let h = run_one_session(parts).await;
    let ended = h.control.ended.lock().unwrap();
    assert_eq!(ended.len(), 1);
    let (token, end) = &ended[0];
    assert!(!token.is_empty());
    assert_eq!(end.reason.as_str(), "client_stop");
    assert_eq!(end.archive.object_prefix, "live-parts/file-1/");
    assert!(end.archive.complete);
    assert_eq!(end.asr_model, "one-final");
    assert_eq!(end.tail.len(), 1);
    assert_eq!(end.tail[0].text, "hello world");
    assert_eq!(end.tail[0].speaker, Some(3));
}

#[tokio::test]
async fn with_no_archive_configured_the_end_says_so() {
    let parts = LiveParts {
        asr: vec![Arc::new(OneFinal)],
        ..LiveParts::default()
    };
    let h = run_one_session(parts).await;
    let ended = h.control.ended.lock().unwrap();
    assert_eq!(ended.len(), 1);
    assert_eq!(ended[0].1.archive, ArchiveOutcome::none());
    assert_eq!(ended[0].1.tail.len(), 1);
}

#[tokio::test]
async fn finished_segments_are_checkpointed_once_retried_with_their_seq_and_not_in_the_tail() {
    let mut s = settings();
    s.checkpoint_every = Duration::from_millis(100);
    let parts = LiveParts {
        asr: vec![Arc::new(OneFinal)],
        ..LiveParts::default()
    };
    let h = serve(1, parts, s, false).await;
    *h.control.fail_checkpoints.lock().unwrap() = 1;
    let mut ws = started(&h, &claims()).await;
    ws.send(audio(0, 640)).await.unwrap();
    for _ in 0..100 {
        if h.control.checkpoints.lock().unwrap().len() >= 2 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    // Two more ticks: nothing new is finished, so nothing more is sent.
    tokio::time::sleep(Duration::from_millis(250)).await;
    ws.send(Message::Text(r#"{"type":"stop"}"#.into()))
        .await
        .unwrap();
    close_code(&mut ws).await;
    for _ in 0..100 {
        if !h.control.ended.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    let sent = h.control.checkpoints.lock().unwrap().clone();
    assert_eq!(sent.len(), 2, "one refused attempt, one stored: {sent:?}");
    for cp in &sent {
        assert_eq!(cp.seq, 1);
        assert_eq!(cp.segments.len(), 1);
        assert_eq!(cp.segments[0].text, "hello world");
        assert_eq!(cp.segments[0].speaker, Some(3));
    }
    let ended = h.control.ended.lock().unwrap();
    assert_eq!(ended.len(), 1);
    assert!(ended[0].1.tail.is_empty(), "{:?}", ended[0].1.tail);
}

/// An archive that records how its session ended it.
#[derive(Clone, Default)]
struct RecordingArchive(Arc<std::sync::Mutex<Vec<&'static str>>>);
struct RecordingArchiveSession(Arc<std::sync::Mutex<Vec<&'static str>>>);

impl Archive for RecordingArchive {
    fn open(&self, _cfg: &ArchiveCfg) -> Result<Box<dyn ArchiveSession>, LiveError> {
        Ok(Box::new(RecordingArchiveSession(Arc::clone(&self.0))))
    }
}

impl ArchiveSession for RecordingArchiveSession {
    fn on_frame(&mut self, _first_sample: u64, _samples: &[i16]) {}
    fn finish(self: Box<Self>) -> std::pin::Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>> {
        self.0.lock().unwrap().push("finish");
        Box::pin(async {
            ArchiveOutcome {
                object_prefix: "live-parts/file-1/".into(),
                total_samples: 640,
                segments: 1,
                pcm_sha256: "ab".repeat(32),
                holes: Vec::new(),
                complete: true,
            }
        })
    }
    fn abort(self: Box<Self>) -> std::pin::Pin<Box<dyn Future<Output = ()> + Send>> {
        self.0.lock().unwrap().push("abort");
        Box::pin(async {})
    }
}

#[tokio::test]
async fn a_revoked_session_aborts_its_archive_and_reports_none() {
    let archive = RecordingArchive::default();
    let parts = LiveParts {
        archive: Some(Arc::new(archive.clone())),
        ..LiveParts::default()
    };
    let h = serve(1, parts, settings(), false).await;
    let c = claims();
    let mut ws = started(&h, &c).await;
    let msg = format!(r#"{{"v":1,"sid":"{}"}}"#, c.sid);
    assert_eq!(h.svc.revocations.apply(msg.as_bytes()), 1);
    let (code, events) = close_code(&mut ws).await;
    assert_eq!(code, Some(4004), "{events:?}");
    for _ in 0..100 {
        if !h.control.ended.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert_eq!(*archive.0.lock().unwrap(), ["abort"]);
    let ended = h.control.ended.lock().unwrap();
    assert_eq!(ended[0].1.reason.as_str(), "revoked");
    assert_eq!(ended[0].1.archive, ArchiveOutcome::none());
}
