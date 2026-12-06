//! The diar-native compatible routes: `POST /diarize` and `POST /embed_window`, with the request
//! and response bodies of diar-native's `docs/API.md`, so the backend's existing client
//! (`diarizer_native.py`, `native_embedding_client.py`) works unchanged against the engine.
//!
//! Differences from the old sidecar, all additive or stricter:
//! - request bodies deny unknown fields: an unknown field is a 400, never a silent ignore (the
//!   `device` incident of backend/app/transcription/CLAUDE.md);
//! - `centroids` is the old dense row form (row `i` is `SPEAKER_{i:02d}`), with a row of zeros
//!   for a speaker that has no centroid; the old client skips a zero-norm row;
//! - the reply carries an added `stage_timings` object, which old clients ignore;
//! - a refusal by admission is a 429 with `Retry-After`; a starting or draining engine is a 503.
//!   `diar_sidecar_status.py` already treats both as retryable backpressure.
//!
//! Routes take the internal secret when `auth.compat_routes_require_secret` is set; `/healthz`
//! and `/readyz` are the server's own.

use std::collections::BTreeMap;
use std::sync::Arc;
use std::time::Duration;

use axum::Router;
use axum::extract::rejection::JsonRejection;
use axum::extract::{DefaultBodyLimit, State as AxState};
use axum::http::{HeaderMap, HeaderName, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Json, Response};
use axum::routing::post;
use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use ot_engine_core::job::StageTimings;
use ot_engine_core::{Class, EngineError, FairnessKey};
use ot_engine_diar::result::dense_centroid_rows;
use ot_engine_diar::{DiarOptions, Diarization, EmbedItemSpec, Skip};
use ot_engine_proto::v1 as pb;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::diar::{CompatDiarIn, Core, Diarizer, EmbedAudio, EmbedIn, Embedder};
use crate::ingest::f32le_samples;

/// Most samples `/embed_window` takes inline: 30 s at 16 kHz.
pub const MAX_INLINE_SAMPLES: usize = 30 * 16_000;
/// Request bodies are limited to what `MAX_INLINE_SAMPLES` encodes to, with room for the JSON.
const BODY_LIMIT: usize = 4 * 1024 * 1024;
const X_REQUEST_ID: HeaderName = HeaderName::from_static("x-request-id");
const X_DIAR_DEVICE: HeaderName = HeaderName::from_static("x-diar-device");
const X_PRIORITY: HeaderName = HeaderName::from_static("x-ot-priority");

/// What the handlers share.
pub(crate) struct State {
    pub core: Arc<Core>,
    pub diarizer: Arc<Diarizer>,
    pub embedder: Arc<Embedder>,
}

/// The two routes.
pub(crate) fn router(state: State) -> Router {
    Router::new()
        .route("/diarize", post(diarize))
        .route("/embed_window", post(embed_window))
        .layer(DefaultBodyLimit::max(BODY_LIMIT))
        .with_state(Arc::new(state))
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct DiarizeBody {
    #[serde(alias = "media_path", alias = "audio_path")]
    wav_path: String,
    file_id: Option<String>,
    /// Classify each speaker's gender; answered only when a gender model is loaded.
    #[serde(default)]
    gender: bool,
    device: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct EmbedWindowBody {
    #[serde(alias = "media_path", alias = "audio_path")]
    wav_path: Option<String>,
    samples_b64: Option<String>,
    start_s: Option<f64>,
    end_s: Option<f64>,
    device: Option<String>,
}

#[derive(Debug, Serialize)]
struct Seg {
    start: f64,
    end: f64,
    speaker: String,
}

#[derive(Debug, Serialize)]
struct DiarizeReply {
    segments: Vec<Seg>,
    exclusive_segments: Vec<Seg>,
    centroids: Vec<Vec<f32>>,
    num_speakers: u32,
    rttm: String,
    /// diar-native's shape: a verdict per label, present only when genders were computed.
    #[serde(skip_serializing_if = "Option::is_none")]
    speaker_gender: Option<BTreeMap<String, GenderOut>>,
    stage_timings: Value,
}

#[derive(Debug, Serialize)]
struct GenderOut {
    label: String,
    confidence: f64,
    windows: u32,
}

fn segs(turns: &[ot_engine_diar::types::Turn]) -> Vec<Seg> {
    turns
        .iter()
        .map(|t| Seg {
            start: t.start,
            end: t.end,
            speaker: t.speaker.to_string(),
        })
        .collect()
}

fn timings(t: &StageTimings) -> Value {
    json!({
        "seconds": t.seconds.iter().map(|(s, v)| (s.as_str(), *v)).collect::<std::collections::BTreeMap<_, _>>(),
        "transfer": {
            "h2d_bytes": t.transfer.h2d_bytes,
            "d2h_bytes": t.transfer.d2h_bytes,
            "pcie_copies": t.transfer.pcie_copies,
            "upstream_h2d_bytes": t.transfer.upstream_h2d_bytes,
        },
        "decode": {
            "first_audio_s": t.decode.first_audio_s,
            "bytes_read": t.decode.bytes_read,
            "object_bytes": t.decode.object_bytes,
        },
    })
}

fn reply_of(d: &Diarization, t: &StageTimings) -> DiarizeReply {
    DiarizeReply {
        segments: segs(&d.overlapping),
        exclusive_segments: segs(&d.exclusive),
        centroids: dense_centroid_rows(d),
        num_speakers: d.num_speakers,
        rttm: d.rttm.clone(),
        speaker_gender: d.gender.as_ref().map(|verdicts| {
            verdicts
                .iter()
                .map(|(label, g)| {
                    (
                        label.to_string(),
                        GenderOut {
                            label: g.label.clone(),
                            confidence: g.confidence,
                            windows: g.windows,
                        },
                    )
                })
                .collect()
        }),
        stage_timings: timings(t),
    }
}

/// The request id: the caller's, with control characters stripped and at most 64 characters, or
/// a fresh one. A caller cannot forge a log record through it.
fn request_id(headers: &HeaderMap) -> String {
    let clean: String = headers
        .get(&X_REQUEST_ID)
        .and_then(|v| v.to_str().ok())
        .map(|v| v.chars().filter(|c| !c.is_control()).take(64).collect())
        .unwrap_or_default();
    if clean.is_empty() {
        uuid::Uuid::new_v4().to_string()
    } else {
        clean
    }
}

fn class_of(headers: &HeaderMap) -> Result<Class, Failure> {
    match headers
        .get(&X_PRIORITY)
        .and_then(|v| v.to_str().ok())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        None | Some("interactive") => Ok(Class::Interactive),
        Some("bulk") => Ok(Class::Bulk),
        Some("backfill") => Ok(Class::Backfill),
        Some(other) => Err(Failure::bad(
            "invalid_input",
            format!("x-ot-priority must be interactive, bulk or backfill, not {other:?}"),
        )),
    }
}

/// A failed request: status, the diar-native `error_class`, a message and an optional retry.
struct Failure {
    status: StatusCode,
    class: &'static str,
    message: String,
    retry_after: Option<Duration>,
}

impl Failure {
    fn bad(class: &'static str, message: String) -> Self {
        Self {
            status: StatusCode::BAD_REQUEST,
            class,
            message,
            retry_after: None,
        }
    }
}

impl From<EngineError> for Failure {
    fn from(e: EngineError) -> Self {
        let message = e.to_string();
        let (status, class, retry_after) = match &e {
            EngineError::ResourceExhausted { retry_after, .. } => (
                StatusCode::TOO_MANY_REQUESTS,
                "admission",
                Some(*retry_after),
            ),
            EngineError::Unavailable(_) => (
                StatusCode::SERVICE_UNAVAILABLE,
                "admission",
                Some(Duration::from_secs(1)),
            ),
            EngineError::InvalidArgument(_) => (StatusCode::BAD_REQUEST, "invalid_input", None),
            EngineError::FailedPrecondition(_) => {
                (StatusCode::NOT_IMPLEMENTED, "unsupported", None)
            }
            EngineError::DeadlineExceeded => (StatusCode::GATEWAY_TIMEOUT, "timeout", None),
            EngineError::Cancelled => (StatusCode::REQUEST_TIMEOUT, "cancelled", None),
            EngineError::Internal(_) => (StatusCode::INTERNAL_SERVER_ERROR, "inference", None),
        };
        Self {
            status,
            class,
            message,
            retry_after,
        }
    }
}

impl From<JsonRejection> for Failure {
    fn from(r: JsonRejection) -> Self {
        Self::bad("invalid_input", r.body_text())
    }
}

/// The reply with the request id (and, on success, the device) set.
fn finish(mut resp: Response, rid: &str, device: Option<&str>) -> Response {
    if let Ok(v) = HeaderValue::from_str(rid) {
        resp.headers_mut().insert(X_REQUEST_ID, v);
    }
    if let Some(Ok(v)) = device.map(HeaderValue::from_str) {
        resp.headers_mut().insert(X_DIAR_DEVICE, v);
    }
    resp
}

fn failed(f: Failure, rid: &str) -> Response {
    let mut resp = (
        f.status,
        Json(json!({"error": f.message, "error_class": f.class})),
    )
        .into_response();
    if let Some(after) = f.retry_after
        && let Ok(v) = HeaderValue::from_str(&after.as_secs().max(1).to_string())
    {
        resp.headers_mut().insert(header::RETRY_AFTER, v);
    }
    tracing::warn!(request_id = %rid, error_class = f.class, status = f.status.as_u16(), "compat request failed");
    finish(resp, rid, None)
}

/// `device` is null or the device the models run on; anything else names what is served.
fn check_device(state: &State, device: Option<&str>) -> Result<(), Failure> {
    let served = state.core.info.device();
    match device {
        None => Ok(()),
        Some(d) if d == served => Ok(()),
        Some(d) => Err(Failure::bad(
            "bad_device",
            format!("device {d:?} is not served; this engine serves: {served}"),
        )),
    }
}

async fn diarize(
    AxState(state): AxState<Arc<State>>,
    headers: HeaderMap,
    body: Result<Json<DiarizeBody>, JsonRejection>,
) -> Response {
    let rid = request_id(&headers);
    match run_diarize(&state, &headers, body).await {
        Ok(json) => finish(
            Json(json).into_response(),
            &rid,
            Some(state.core.info.device()),
        ),
        Err(f) => failed(f, &rid),
    }
}

async fn run_diarize(
    state: &State,
    headers: &HeaderMap,
    body: Result<Json<DiarizeBody>, JsonRejection>,
) -> Result<DiarizeReply, Failure> {
    let Json(body) = body?;
    check_device(state, body.device.as_deref())?;
    let class = class_of(headers)?;
    let input = CompatDiarIn {
        source: pb::Source {
            location: Some(pb::source::Location::ScratchPath(body.wav_path)),
        },
        file_id: body.file_id.unwrap_or_else(|| "file1".to_owned()),
        // The old route always returned centroids; the client decides whether to use them.
        opts: DiarOptions {
            return_centroids: true,
            request_gender: body.gender,
        },
    };
    let (done, t) = state
        .diarizer
        .run(class, FairnessKey::default(), input)
        .await?;
    Ok(reply_of(&done.diarization, &t))
}

async fn embed_window(
    AxState(state): AxState<Arc<State>>,
    headers: HeaderMap,
    body: Result<Json<EmbedWindowBody>, JsonRejection>,
) -> Response {
    let rid = request_id(&headers);
    match run_embed(&state, &headers, body).await {
        Ok(v) => finish(
            Json(json!({"embedding": v})).into_response(),
            &rid,
            Some(state.core.info.device()),
        ),
        Err(f) => failed(f, &rid),
    }
}

/// Where the window's audio comes from, and the span of it to embed.
fn audio_of(body: EmbedWindowBody) -> Result<(EmbedAudio, (f64, f64)), Failure> {
    match (body.wav_path, body.samples_b64) {
        (Some(_), Some(_)) | (None, None) => Err(Failure::bad(
            "invalid_input",
            "send exactly one of wav_path and samples_b64".into(),
        )),
        (Some(path), None) => {
            let (Some(start), Some(end)) = (body.start_s, body.end_s) else {
                return Err(Failure::bad(
                    "invalid_input",
                    "wav_path needs start_s and end_s".into(),
                ));
            };
            let source = pb::Source {
                location: Some(pb::source::Location::ScratchPath(path)),
            };
            Ok((
                EmbedAudio::Source {
                    source,
                    audio_stream_index: None,
                },
                (start, end),
            ))
        }
        (None, Some(b64)) => {
            if b64.len() > (MAX_INLINE_SAMPLES * 4).div_ceil(3) * 4 {
                return Err(Failure::bad(
                    "invalid_input",
                    "samples_b64 is longer than 30 s of audio".into(),
                ));
            }
            let bytes = STANDARD
                .decode(b64)
                .map_err(|_| Failure::bad("invalid_input", "samples_b64 is not base64".into()))?;
            let samples = f32le_samples(&bytes)?;
            if samples.len() > MAX_INLINE_SAMPLES {
                return Err(Failure::bad(
                    "invalid_input",
                    "samples_b64 is longer than 30 s of audio".into(),
                ));
            }
            let seconds = samples.len() as f64 / 16_000.0;
            Ok((EmbedAudio::Samples(Arc::new(samples)), (0.0, seconds)))
        }
    }
}

async fn run_embed(
    state: &State,
    headers: &HeaderMap,
    body: Result<Json<EmbedWindowBody>, JsonRejection>,
) -> Result<Vec<f32>, Failure> {
    let Json(body) = body?;
    check_device(state, body.device.as_deref())?;
    let class = class_of(headers)?;
    let (audio, span) = audio_of(body)?;
    let input = EmbedIn {
        audio,
        items: vec![EmbedItemSpec {
            id: "w".into(),
            windows: vec![span],
        }],
        request_gender: false,
    };
    let done = state
        .embedder
        .run(class, FairnessKey::default(), input, span.1 - span.0)
        .await?;
    let result = done
        .results
        .into_iter()
        .next()
        .ok_or_else(|| EngineError::Internal("the embedder returned no item".into()))?;
    match result.outcome {
        Ok(pooled) => Ok(pooled.vector.to_vec()),
        Err(Skip::TooShort) => Err(Failure::bad(
            "invalid_input",
            "the window is shorter than the model's minimum".into(),
        )),
        Err(Skip::OutOfRange | Skip::NoWindows) => Err(Failure::bad(
            "invalid_input",
            "the window lies outside the audio".into(),
        )),
    }
}

/// Parses a request body exactly as the handler of `route` would, without running anything:
/// the JSON, the unknown-field rule, the path aliases and the `samples_b64` decoding. The fuzz
/// target `compat_requests` calls it with arbitrary bytes, which must never panic.
///
/// # Errors
///
/// The message of the 400 the handler would send.
pub fn parse_body(route: &str, body: &[u8]) -> Result<(), String> {
    match route {
        "/diarize" => serde_json::from_slice::<DiarizeBody>(body)
            .map(|_| ())
            .map_err(|e| e.to_string()),
        "/embed_window" => {
            let parsed =
                serde_json::from_slice::<EmbedWindowBody>(body).map_err(|e| e.to_string())?;
            audio_of(parsed).map(|_| ()).map_err(|f| f.message)
        }
        other => Err(format!("{other} is not a compatible route")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bodies_parse_as_the_handlers_do() {
        assert!(parse_body("/diarize", br#"{"audio_path":"/a.wav"}"#).is_ok());
        assert!(parse_body("/diarize", br#"{"wav_path":"/a.wav","extra":1}"#).is_err());
        assert!(parse_body("/diarize", b"\xff\xfe").is_err());
        assert!(parse_body("/embed_window", br#"{"samples_b64":"AAAAAA=="}"#).is_ok());
        assert!(parse_body("/embed_window", br#"{"samples_b64":"AAA"}"#).is_err());
        assert!(parse_body("/embed_window", b"{}").is_err());
        assert!(parse_body("/other", b"{}").is_err());
    }
}
