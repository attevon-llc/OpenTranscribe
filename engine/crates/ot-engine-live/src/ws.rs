//! The `/v1/live` route: header checks, the upgrade, and the socket writer (§3.4 handshake).
//!
//! Before upgrading: a draining engine answers 503; a `token` query parameter is refused with 400 (a token in a URL lands in
//! access logs), a missing or disallowed `Origin` with 403 (cross-site WebSocket hijacking),
//! and a request that does not offer both `ot-live.v1` and `ot-live.token.<JWS>` with 400.
//! The token is then verified and its `jti` burnt; a refused token still gets the upgrade
//! (answering `ot-live.v1`, as the browser requires) and is closed at once with 4003, so the
//! client can tell a bad token from a network failure. Nothing is read from such a socket.
//!
//! Docs: <https://docs.rs/axum/0.8.9/axum/extract/ws/struct.WebSocketUpgrade.html>
//! (`protocols`, `max_message_size`, `on_failed_upgrade`); RFC 6455 §1.9, §4.2.2, §7.4.

use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use axum::extract::ws::{CloseFrame, Message, WebSocket, WebSocketUpgrade};
use axum::extract::{RawQuery, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use futures_util::SinkExt;
use futures_util::StreamExt;
use futures_util::stream::{SplitSink, SplitStream};
use ot_engine_core::metrics::{PhaseLabels, StartPhase};
use tokio::sync::mpsc;
use tokio_util::sync::CancellationToken;

use crate::auth::{self, AuthError};
use crate::protocol::{CloseCode, MAX_PAYLOAD_BYTES, PROTOCOL, TOKEN_PROTOCOL_PREFIX};
use crate::service::LiveService;
use crate::sink::EventSink;

/// The route path.
pub(crate) const PATH: &str = "/v1/live";
/// Largest WebSocket message read: above the largest audio frame, so an oversized frame is
/// refused by the session with 4413 rather than by the transport.
const MAX_MESSAGE_BYTES: usize = 64 * 1024;

/// The `/v1/live` router over `svc`.
pub fn router(svc: Arc<LiveService>) -> axum::Router {
    axum::Router::new()
        .route(PATH, get(handshake))
        .with_state(svc)
}

async fn handshake(
    State(svc): State<Arc<LiveService>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
    ws: WebSocketUpgrade,
) -> Response {
    if svc.shutdown.is_cancelled() {
        return (StatusCode::SERVICE_UNAVAILABLE, "the engine is draining").into_response();
    }
    if query.is_some_and(|q| {
        q.split('&')
            .any(|kv| kv == "token" || kv.starts_with("token="))
    }) {
        return (
            StatusCode::BAD_REQUEST,
            "the live token goes in Sec-WebSocket-Protocol",
        )
            .into_response();
    }
    if !origin_allowed(&headers, &svc.settings.allowed_origins) {
        return (StatusCode::FORBIDDEN, "origin not allowed").into_response();
    }
    let Some(token) = offered_token(&headers) else {
        return (
            StatusCode::BAD_REQUEST,
            "offer ot-live.v1 and ot-live.token.<token>",
        )
            .into_response();
    };
    let started = Instant::now();
    let checked = check_token(&svc, &token).await;
    svc.metrics
        .live
        .session_start_seconds
        .get_or_create(&PhaseLabels {
            phase: StartPhase::Verify,
        })
        .observe(started.elapsed().as_secs_f64());
    let ws = ws
        .protocols([PROTOCOL])
        .max_message_size(MAX_MESSAGE_BYTES)
        .max_frame_size(MAX_MESSAGE_BYTES)
        .on_failed_upgrade(|e| tracing::debug!(error = %e, "live upgrade failed"));
    match checked {
        // Tracked, so the drain's wait cannot finish between a session's end and the spawn of
        // its end report.
        Ok(claims) => ws.on_upgrade(move |socket| {
            let tasks = svc.tasks.clone();
            tasks.track_future(crate::session::run(socket, svc, claims, token))
        }),
        Err(e) => {
            tracing::info!(error = %e, "live token refused");
            let grace = svc.settings.close_grace;
            ws.on_upgrade(move |socket| {
                close_now(socket, CloseCode::TokenInvalid, "token refused", grace)
            })
        }
    }
}

/// Whether the handshake's `Origin` may open a socket: in the allow-list, or the origin the page
/// itself was served from (the `Host` the proxy forwards, under the scheme of `X-Forwarded-Proto`,
/// `http` when absent). The engine is reached only through nginx or the dev proxy, which set both,
/// so a same-origin SPA needs no per-deployment list; this is the API's own `/api/ws` rule
/// (`_origin_is_allowed`). A browser cannot forge `Origin` or `Host`, and the token is still
/// required, so a scripted client that fakes them gains nothing.
fn origin_allowed(headers: &HeaderMap, allowed: &[String]) -> bool {
    let text = |name| headers.get(name).and_then(|v| v.to_str().ok());
    let Some(origin) = text(header::ORIGIN) else {
        return false;
    };
    if allowed.iter().any(|a| a.eq_ignore_ascii_case(origin)) {
        return true;
    }
    let Some(host) = text(header::HOST) else {
        return false;
    };
    let scheme = headers
        .get("x-forwarded-proto")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("http");
    origin
        .strip_prefix(scheme)
        .and_then(|rest| rest.strip_prefix("://"))
        .is_some_and(|authority| authority.eq_ignore_ascii_case(host))
}

async fn check_token(svc: &LiveService, token: &str) -> Result<auth::LiveClaims, AuthError> {
    let claims = auth::verify(&svc.keys, token, &svc.settings.engine_name, unix_now_s())?;
    auth::burn_once(svc.jti.as_ref(), &claims).await?;
    Ok(claims)
}

/// The token from `Sec-WebSocket-Protocol`, if `ot-live.v1` is offered too.
fn offered_token(headers: &HeaderMap) -> Option<String> {
    let offered: Vec<&str> = headers
        .get_all(header::SEC_WEBSOCKET_PROTOCOL)
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(','))
        .map(str::trim)
        .collect();
    if !offered.contains(&PROTOCOL) {
        return None;
    }
    let mut tokens = offered
        .iter()
        .filter_map(|p| p.strip_prefix(TOKEN_PROTOCOL_PREFIX));
    let token = tokens.next()?;
    (tokens.next().is_none() && !token.is_empty()).then(|| token.to_owned())
}

/// Sends one Close and completes the closing handshake: the client's audio may already be on
/// its way, and dropping a socket with unread data would reset the connection and take the close
/// code with it (see [`await_peer_close`]).
async fn close_now(socket: WebSocket, code: CloseCode, reason: &'static str, grace: Duration) {
    let (mut tx, mut rx) = socket.split();
    let frame = CloseFrame {
        code: code.code(),
        reason: reason.into(),
    };
    // The peer may already be gone; nothing to do then.
    if tx.send(Message::Close(Some(frame))).await.is_ok() {
        await_peer_close(&mut rx, grace).await;
    }
}

/// Unix time, s.
pub(crate) fn unix_now_s() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

/// Unix time, µs.
pub(crate) fn unix_now_us() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_micros()).unwrap_or(u64::MAX))
}

/// What the session asks the writer to send besides events.
#[derive(Debug)]
pub(crate) enum Control {
    /// A WebSocket Ping with this payload.
    Ping(Vec<u8>),
    /// Send what is queued, then this close frame, then stop.
    Close(CloseCode, &'static str),
}

/// Sends queued events, Pings and the final close. Stops when `stop` is cancelled (the
/// session gave up on a stalled client) or after the close frame.
pub(crate) async fn writer(
    mut tx: SplitSink<WebSocket, Message>,
    sink: EventSink,
    mut control: mpsc::Receiver<Control>,
    stop: CancellationToken,
) {
    let run = async {
        loop {
            tokio::select! {
                () = sink.ready() => {
                    for frame in sink.drain() {
                        let text = serde_json::to_string(&frame).map_err(|e| e.to_string())?;
                        tx.send(Message::Text(text.into())).await.map_err(|e| e.to_string())?;
                    }
                }
                ctl = control.recv() => match ctl {
                    Some(Control::Ping(p)) => {
                        tx.send(Message::Ping(p.into())).await.map_err(|e| e.to_string())?;
                    }
                    Some(Control::Close(code, reason)) => {
                        for frame in sink.drain() {
                            let text = serde_json::to_string(&frame).map_err(|e| e.to_string())?;
                            tx.send(Message::Text(text.into())).await.map_err(|e| e.to_string())?;
                        }
                        let frame = CloseFrame { code: code.code(), reason: reason.into() };
                        tx.send(Message::Close(Some(frame))).await.map_err(|e| e.to_string())?;
                        return Ok::<(), String>(());
                    }
                    None => return Ok(()),
                },
            }
        }
    };
    tokio::select! {
        () = stop.cancelled() => {}
        res = run => if let Err(e) = res {
            tracing::debug!(error = %e, "live socket writer stopped");
        },
    }
}

/// Reads and discards what the client still sends after the engine's Close, until the client's
/// own Close (or the end of the stream), for at most `within`.
///
/// Dropping a TCP socket that holds unread data resets the connection, and the client then loses
/// the Close frame still on its way. RFC 6455 §7.1.1 has the server wait for the peer's Close
/// before it closes the TCP connection, and tungstenite's `WebSocket::close` docs say to keep
/// reading until the handshake completes. The wait is bounded, so a client that never answers
/// cannot hold the session's task.
///
/// Docs: <https://docs.rs/tungstenite/0.29.0/tungstenite/protocol/struct.WebSocket.html#method.close>
pub(crate) async fn await_peer_close(rx: &mut SplitStream<WebSocket>, within: Duration) {
    let drain = async {
        while let Some(Ok(msg)) = rx.next().await {
            if matches!(msg, Message::Close(_)) {
                break;
            }
        }
    };
    if tokio::time::timeout(within, drain).await.is_err() {
        tracing::debug!("client did not answer the close in time");
    }
}

/// Bound of the writer's control channel (a Ping every 10 s and one close).
pub(crate) const CONTROL_CAPACITY: usize = 4;

/// Largest frame payload, for `ready.limits` (ms of audio).
pub(crate) const MAX_FRAME_MS: u32 = (MAX_PAYLOAD_BYTES / 32) as u32;
