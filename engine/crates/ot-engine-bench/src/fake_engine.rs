//! A scripted server speaking protocol v1, for this crate's tests, the frontend's manual checks
//! and an end-to-end smoke when no GPU is around. It is a test tool: nothing in
//! `ot-engine-server` depends on it, and it never verifies a token, only that one was offered.
//!
//! The script is JSON lines, `{"at_audio_ms": N, "delay_ms": D, "event": {…}}`: once the audio the
//! client sent covers `N` milliseconds, the event is sent `D` milliseconds later. `seq` and `t`
//! are filled in by the server (`seq` strictly increasing, `t` the seconds of audio received).

use std::net::SocketAddr;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use serde::Deserialize;
use serde_json::{Value, json};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::mpsc;
use tokio_tungstenite::accept_hdr_async;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::tungstenite::handshake::server::{ErrorResponse, Request, Response};
use tokio_tungstenite::tungstenite::http::{HeaderValue, StatusCode};

use crate::protocol::{AUDIO_HEADER_LEN, SAMPLE_RATE, SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX};

/// Bound of the per-connection outbound queue.
const OUTBOUND: usize = 256;
/// How long a client has to send `start`.
const START_TIMEOUT: Duration = Duration::from_secs(5);

/// One scripted event.
#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct Entry {
    /// Send once the audio received covers this many milliseconds.
    pub at_audio_ms: u64,
    /// Then wait this many milliseconds.
    pub delay_ms: u64,
    /// The event; `seq` and `t` are added.
    pub event: Value,
}

/// A parsed script.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Script {
    entries: Vec<Entry>,
}

impl Script {
    /// Parses JSON lines (blank lines allowed).
    ///
    /// # Errors
    ///
    /// The first malformed line, numbered.
    pub fn parse(text: &str) -> Result<Self, String> {
        let mut entries = Vec::new();
        for (n, line) in text
            .lines()
            .enumerate()
            .filter(|(_, l)| !l.trim().is_empty())
        {
            let entry: Entry =
                serde_json::from_str(line).map_err(|e| format!("script line {}: {e}", n + 1))?;
            entries.push(entry);
        }
        entries.sort_by_key(|e| e.at_audio_ms);
        Ok(Self { entries })
    }
}

/// The engine's same-origin rule (`ot-engine-live` `origin_allowed`, no allow-list): the handshake
/// must carry an `Origin` equal to `http://<Host>`.
fn same_origin(req: &Request) -> bool {
    let text = |name: &str| req.headers().get(name).and_then(|v| v.to_str().ok());
    match (text("Origin"), text("Host")) {
        (Some(origin), Some(host)) => origin
            .strip_prefix("http://")
            .is_some_and(|authority| authority.eq_ignore_ascii_case(host)),
        _ => false,
    }
}

fn check_handshake(req: &Request, mut resp: Response) -> Result<Response, ErrorResponse> {
    if !same_origin(req) {
        let mut refused = ErrorResponse::new(Some("origin not allowed".to_owned()));
        *refused.status_mut() = StatusCode::FORBIDDEN;
        return Err(refused);
    }
    let offered = req
        .headers()
        .get("Sec-WebSocket-Protocol")
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default();
    let has = |wanted: &str| offered.split(',').any(|p| p.trim().starts_with(wanted));
    if !has(SUBPROTOCOL) || !has(TOKEN_SUBPROTOCOL_PREFIX) {
        let mut refused = ErrorResponse::new(Some("token or subprotocol missing".to_owned()));
        *refused.status_mut() = StatusCode::BAD_REQUEST;
        return Err(refused);
    }
    resp.headers_mut().insert(
        "Sec-WebSocket-Protocol",
        HeaderValue::from_static(SUBPROTOCOL),
    );
    Ok(resp)
}

/// Serves connections from `listener` until the task is dropped.
///
/// # Errors
///
/// The listener's I/O error.
pub async fn serve(listener: TcpListener, script: Arc<Script>) -> std::io::Result<()> {
    loop {
        let (stream, _peer) = listener.accept().await?;
        let script = Arc::clone(&script);
        tokio::spawn(async move {
            let _ = connection(stream, script).await;
        });
    }
}

/// The address `listener` is bound to.
///
/// # Errors
///
/// The socket's I/O error.
pub fn local_addr(listener: &TcpListener) -> std::io::Result<SocketAddr> {
    listener.local_addr()
}

type AnyResult<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

async fn connection(stream: TcpStream, script: Arc<Script>) -> AnyResult<()> {
    let socket = accept_hdr_async(stream, check_handshake).await?;
    let (mut sink, mut incoming) = socket.split();
    let (out, mut queue) = mpsc::channel::<Value>(OUTBOUND);
    let audio_ms = Arc::new(AtomicU64::new(0));

    let writer_audio = Arc::clone(&audio_ms);
    let writer = tokio::spawn(async move {
        let mut seq = 0_u64;
        while let Some(mut event) = queue.recv().await {
            seq += 1;
            let last = event.get("type").and_then(Value::as_str) == Some("ended");
            if let Some(map) = event.as_object_mut() {
                map.insert("seq".into(), json!(seq));
                map.insert(
                    "t".into(),
                    json!(writer_audio.load(Ordering::Relaxed) as f64 / 1000.0),
                );
            }
            if sink.send(Message::text(event.to_string())).await.is_err() || last {
                break;
            }
        }
        let _ = sink.close().await;
    });

    let first = tokio::time::timeout(START_TIMEOUT, incoming.next()).await;
    let Ok(Some(Ok(Message::Text(start)))) = first else {
        return Ok(());
    };
    let parsed: Value = serde_json::from_str(start.as_str()).unwrap_or_default();
    let ready = json!({"type":"ready","engine":parsed["engine"],"commit_policy":"streaming",
        "tick_ms":160,"voiceprints":"off","captions":"live"});
    out.send(ready).await?;

    let mut next = 0;
    let mut pending = tokio::task::JoinSet::new();
    while let Some(Ok(message)) = incoming.next().await {
        match message {
            Message::Binary(frame) if frame.len() >= AUDIO_HEADER_LEN => {
                let samples = (frame.len() - AUDIO_HEADER_LEN) / 2;
                let ms = audio_ms.fetch_add(
                    samples as u64 * 1000 / u64::from(SAMPLE_RATE),
                    Ordering::Relaxed,
                ) + samples as u64 * 1000 / u64::from(SAMPLE_RATE);
                while let Some(entry) = script.entries.get(next).filter(|e| e.at_audio_ms <= ms) {
                    next += 1;
                    let (out, event, delay) = (out.clone(), entry.event.clone(), entry.delay_ms);
                    pending.spawn(async move {
                        tokio::time::sleep(Duration::from_millis(delay)).await;
                        let _ = out.send(event).await;
                    });
                }
            }
            Message::Text(text) => match serde_json::from_str::<Value>(text.as_str()) {
                Ok(v) if v["type"] == "clock" => {
                    let now = std::time::SystemTime::now()
                        .duration_since(std::time::UNIX_EPOCH)
                        .map_or(0, |d| u64::try_from(d.as_micros()).unwrap_or(0));
                    out.send(json!({"type":"clock","t0_us":v["t0_us"],"t1_us":now,"t2_us":now}))
                        .await?;
                }
                Ok(v) if v["type"] == "stop" => {
                    // Events already scheduled go out before `ended`.
                    while pending.join_next().await.is_some() {}
                    out.send(json!({"type":"ended","reason":"client_stop",
                        "duration_s": audio_ms.load(Ordering::Relaxed) as f64 / 1000.0}))
                        .await?;
                    break;
                }
                _ => {}
            },
            Message::Close(_) => break,
            _ => {}
        }
    }
    drop(out);
    let _ = writer.await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_script_is_json_lines_sorted_by_audio_time_and_a_bad_line_is_numbered() {
        let script = Script::parse(
            "{\"at_audio_ms\":2000,\"delay_ms\":1,\"event\":{\"type\":\"b\"}}\n\n\
             {\"at_audio_ms\":1000,\"delay_ms\":1,\"event\":{\"type\":\"a\"}}\n",
        )
        .unwrap_or_default();
        assert_eq!(script.entries[0].event["type"], "a");
        let err = Script::parse("{\"at_audio_ms\":1}\n").unwrap_err();
        assert!(err.starts_with("script line 1:"), "{err}");
    }
}
