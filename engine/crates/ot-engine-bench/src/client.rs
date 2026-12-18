//! One simulated stream: handshake with the subprotocol token, `start`, a `clock` exchange, paced
//! audio, `stop`; every frame sent and every event received goes into the run log with its time.
//!
//! Docs: <https://docs.rs/tokio-tungstenite/0.29.0/tokio_tungstenite/> (`connect_async`, the
//! subprotocol is an ordinary `Sec-WebSocket-Protocol` request header).

use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use futures_util::{SinkExt, StreamExt};
use tokio::sync::mpsc;
use tokio::time::Instant;
use tokio_tungstenite::connect_async;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::http::HeaderValue;

use crate::pacer::Pacer;
use crate::protocol::{
    SAMPLE_RATE, STOP_FRAME, SUBPROTOCOL, Start, TOKEN_SUBPROTOCOL_PREFIX, audio_frame, clock_frame,
};
use crate::report::Line;

/// How often a `clock` frame is sent after the first.
const CLOCK_EVERY: Duration = Duration::from_secs(10);
/// How long the harness waits for the server's `ended` after `stop`.
const DRAIN: Duration = Duration::from_secs(10);

/// What can go wrong running a session.
#[derive(Debug, thiserror::Error)]
pub enum ClientError {
    /// The URL or the token is not usable in a request.
    #[error("request: {0}")]
    Request(String),
    /// The server refused or the connection failed.
    #[error("connect: {0}")]
    Connect(String),
    /// A frame could not be sent.
    #[error("send: {0}")]
    Send(String),
    /// The audio could not be read.
    #[error("audio: {0}")]
    Audio(String),
}

/// The run's zero: one monotonic instant and the wall-clock time it was taken at.
#[derive(Debug, Clone, Copy)]
pub struct RunClock {
    start: Instant,
    /// Microseconds since the Unix epoch at `start`.
    pub started_unix_us: u64,
}

impl RunClock {
    /// Now is the run's zero.
    #[must_use]
    pub fn now() -> Self {
        Self {
            start: Instant::now(),
            started_unix_us: unix_us(),
        }
    }

    /// Microseconds since the zero.
    #[must_use]
    pub(crate) fn us(&self) -> u64 {
        self.us_at(Instant::now())
    }

    /// Microseconds from the zero to `at` (0 for an instant before it).
    #[must_use]
    pub(crate) fn us_at(&self, at: Instant) -> u64 {
        u64::try_from(at.saturating_duration_since(self.start).as_micros()).unwrap_or(u64::MAX)
    }
}

fn unix_us() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_micros()).unwrap_or(u64::MAX))
}

/// Mono PCM16 at 16 kHz.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Audio {
    /// The samples.
    pub samples: Vec<i16>,
}

impl Audio {
    /// The WAV at `path` from `offset_s`, at most `max_s` seconds (`None` = to the end). The file
    /// must already be mono 16-bit 16 kHz: the harness sends what the corpus holds and never
    /// resamples, because a resampler here would be a second one to keep honest.
    ///
    /// # Errors
    ///
    /// [`ClientError::Audio`] for an unreadable file or another format.
    pub fn from_wav(path: &Path, offset_s: f64, max_s: Option<f64>) -> Result<Self, ClientError> {
        let bad = |m: String| ClientError::Audio(format!("{}: {m}", path.display()));
        let mut reader = hound::WavReader::open(path).map_err(|e| bad(e.to_string()))?;
        let spec = reader.spec();
        if spec.channels != 1
            || spec.sample_rate != SAMPLE_RATE
            || spec.bits_per_sample != 16
            || spec.sample_format != hound::SampleFormat::Int
        {
            return Err(bad(format!("{spec:?} is not mono 16-bit 16 kHz")));
        }
        let skip = (offset_s.max(0.0) * f64::from(SAMPLE_RATE)) as usize;
        let take = max_s.map_or(usize::MAX, |s| (s * f64::from(SAMPLE_RATE)) as usize);
        let samples = reader
            .samples::<i16>()
            .skip(skip)
            .take(take)
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| bad(e.to_string()))?;
        Ok(Self { samples })
    }
}

/// What a session needs.
#[derive(Debug, Clone)]
pub struct Config {
    /// Index in the plan; the `s` of every log line.
    pub session: usize,
    /// `ws://…/v1/live`.
    pub ws_url: String,
    /// The session token (a compact JWS).
    pub token: String,
    /// Language code or `auto`.
    pub language: String,
    /// Engine id or `auto`.
    pub engine: String,
    /// Frame length in milliseconds (20 to 200).
    pub frame_ms: u32,
    /// The handshake's `Origin`; `None` derives `http(s)://<authority of ws_url>`, which the
    /// engine accepts as same-origin.
    pub origin: Option<String>,
}

/// How a session ended.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Summary {
    /// Frames sent.
    pub frames: u64,
    /// Server events received.
    pub events: u64,
    /// The server's `ended` event arrived.
    pub ended: bool,
}

fn request(
    cfg: &Config,
) -> Result<tokio_tungstenite::tungstenite::handshake::client::Request, ClientError> {
    let mut req = cfg
        .ws_url
        .as_str()
        .into_client_request()
        .map_err(|e| ClientError::Request(e.to_string()))?;
    let protocols = format!("{SUBPROTOCOL}, {TOKEN_SUBPROTOCOL_PREFIX}{}", cfg.token);
    let value =
        HeaderValue::from_str(&protocols).map_err(|e| ClientError::Request(e.to_string()))?;
    req.headers_mut().insert("Sec-WebSocket-Protocol", value);
    let origin = match &cfg.origin {
        Some(origin) => origin.clone(),
        None => same_origin(&req),
    };
    let origin = HeaderValue::from_str(&origin).map_err(|e| ClientError::Request(e.to_string()))?;
    req.headers_mut().insert("Origin", origin);
    Ok(req)
}

/// The origin a page served by the engine's own host would send: the request's scheme (`ws` is
/// `http`, `wss` is `https`) and authority. The engine refuses a handshake without an `Origin`.
fn same_origin(req: &tokio_tungstenite::tungstenite::handshake::client::Request) -> String {
    let scheme = if req.uri().scheme_str() == Some("wss") {
        "https"
    } else {
        "http"
    };
    let authority = req.uri().authority().map_or("", |a| a.as_str());
    format!("{scheme}://{authority}")
}

/// Plays `audio` to the engine in real time and logs what happened to `log`.
///
/// # Errors
///
/// [`ClientError`] when the connection is refused or a frame cannot be sent.
pub async fn run_session(
    cfg: &Config,
    audio: &Audio,
    clock: RunClock,
    log: mpsc::Sender<Line>,
) -> Result<Summary, ClientError> {
    let (socket, _response) = connect_async(request(cfg)?)
        .await
        .map_err(|e| ClientError::Connect(e.to_string()))?;
    let (mut sink, mut stream) = socket.split();
    let send = |e: tokio_tungstenite::tungstenite::Error| ClientError::Send(e.to_string());

    let start = serde_json::to_string(&Start::new(&cfg.language, &cfg.engine, cfg.frame_ms))
        .map_err(|e| ClientError::Request(e.to_string()))?;
    sink.send(Message::text(start)).await.map_err(send)?;
    sink.send(Message::text(clock_frame(unix_us())))
        .await
        .map_err(send)?;

    let session = cfg.session;
    let events_log = log.clone();
    let mut reader = tokio::spawn(async move {
        let (mut events, mut ended) = (0_u64, false);
        while let Some(Ok(message)) = stream.next().await {
            let ev = match message {
                Message::Text(text) => serde_json::from_str(text.as_str()).unwrap_or_else(
                    |_| serde_json::json!({"type": "harness_unparsed", "text": text.as_str()}),
                ),
                Message::Close(frame) => serde_json::json!({
                    "type": "harness_closed",
                    "code": frame.as_ref().map_or(1005, |f| u16::from(f.code)),
                }),
                _ => continue,
            };
            let us = clock.us();
            events += 1;
            ended |= ev.get("type").and_then(serde_json::Value::as_str) == Some("ended");
            if events_log
                .send(Line::Event { s: session, us, ev })
                .await
                .is_err()
            {
                break;
            }
        }
        (events, ended)
    });

    let frame_samples = (SAMPLE_RATE / 1000 * cfg.frame_ms) as usize;
    let mut pacer = Pacer::new(
        Instant::now(),
        Duration::from_millis(u64::from(cfg.frame_ms)),
    );
    let mut next_clock = Instant::now() + CLOCK_EVERY;
    let mut frames = 0_u64;
    for (n, chunk) in audio.samples.chunks(frame_samples).enumerate() {
        let slot = pacer.tick().await;
        let first = (n * frame_samples) as u64;
        let frame = audio_frame(first, unix_us(), chunk);
        let us = clock.us();
        sink.send(Message::binary(frame)).await.map_err(send)?;
        frames += 1;
        if log
            .send(Line::Frame {
                s: session,
                n: n as u64,
                fs: first,
                due: clock.us_at(slot.due),
                us,
            })
            .await
            .is_err()
        {
            break;
        }
        if Instant::now() >= next_clock {
            next_clock += CLOCK_EVERY;
            sink.send(Message::text(clock_frame(unix_us())))
                .await
                .map_err(send)?;
        }
    }
    sink.send(Message::text(STOP_FRAME)).await.map_err(send)?;
    let (events, ended) = match tokio::time::timeout(DRAIN, &mut reader).await {
        Ok(joined) => joined.unwrap_or((0, false)),
        Err(_) => {
            // The server never closed: stop reading so the log channel can close.
            reader.abort();
            (0, false)
        }
    };
    Ok(Summary {
        frames,
        events,
        ended,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg(ws_url: &str, origin: Option<&str>) -> Config {
        Config {
            session: 0,
            ws_url: ws_url.into(),
            token: "t".into(),
            language: "en".into(),
            engine: "auto".into(),
            frame_ms: 40,
            origin: origin.map(str::to_owned),
        }
    }

    fn origin(c: &Config) -> String {
        let req = request(c).unwrap();
        req.headers()["Origin"].to_str().unwrap().to_owned()
    }

    #[test]
    fn the_origin_is_the_http_form_of_the_ws_authority() {
        assert_eq!(
            origin(&cfg("ws://127.0.0.1:8710/v1/live", None)),
            "http://127.0.0.1:8710"
        );
    }

    #[test]
    fn a_wss_url_gets_an_https_origin() {
        assert_eq!(
            origin(&cfg("wss://live.example.org/engine/e1/v1/live", None)),
            "https://live.example.org"
        );
    }

    #[test]
    fn an_explicit_origin_replaces_the_derived_one() {
        assert_eq!(
            origin(&cfg(
                "ws://127.0.0.1:1/v1/live",
                Some("https://app.example")
            )),
            "https://app.example"
        );
    }
}
