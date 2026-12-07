//! The playback routes (docs/design/v080_media_playback_plan.md section 3.1), always behind the
//! internal secret: the backend proxies the browser's playlist, init and segment requests here
//! after its own authorization, so the engine is never reached from outside.
//!
//! | Route | Answer |
//! |---|---|
//! | `PUT /v1/playback/sessions/{sid}` | `202 {state, segment_count?}`; `503 {code: playback_busy, reason}` |
//! | `GET /v1/playback/sessions/{sid}/main.m3u8` | the VOD playlist; `503` + `Retry-After` while preparing |
//! | `GET /v1/playback/sessions/{sid}/init.mp4` | the init segment |
//! | `GET /v1/playback/sessions/{sid}/seg/{n}.m4s` | a segment, `Range` honoured (206) |
//! | `DELETE /v1/playback/sessions/{sid}` | ends the session's job; the cache stays |
//! | `PUT /v1/playback/renders/{sid}` | a pre-render: the same body, the whole rendition written unthrottled |
//! | `GET /v1/playback/renders/{sid}` | `{state: preparing\|waiting\|rendering\|done\|failed, done, total}`; drives the job |
//! | `DELETE /v1/playback/files/{file_uuid}` | ends the file's sessions, deletes its cache |
//! | `GET /v1/playback/status` | sessions, jobs, cache bytes |
//!
//! Files are served with tower-http's `ServeFile` (`Range`, `Last-Modified`, conditional
//! requests). Every route has a timeout a little over the longest wait it may take.
//!
//! Docs: <https://docs.rs/tower-http/0.7.1/tower_http/services/fs/struct.ServeFile.html>,
//! <https://docs.rs/axum/0.8.9/axum/extract/struct.Path.html>, RFC 8216 section 4 (media types).

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use axum::Router;
use axum::extract::{Path, Request, State};
use axum::http::{HeaderValue, StatusCode, header};
use axum::middleware;
use axum::response::{IntoResponse, Json, Response};
use axum::routing::{delete, get, put};
use ot_engine_audio::ffmpeg::args::PlaybackPipeline;
use ot_engine_config::PlaybackConfig;
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::rendition::{EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{
    OpenRequest, Playback, PlaybackError, RenderStatus, SessionState,
};
use ot_engine_playback::settings::PlaybackSettings;
use serde::Deserialize;
use tower::ServiceExt as _;
use tower_http::services::ServeFile;
use tower_http::timeout::TimeoutLayer;

use crate::secret::Secret;

/// How often idle sessions and the cache are swept.
pub const SWEEP_INTERVAL: Duration = Duration::from_secs(60);

/// The service's bounds from `[playback]`.
#[must_use]
pub fn settings(c: &PlaybackConfig) -> PlaybackSettings {
    const MIB: u64 = 1 << 20;
    PlaybackSettings {
        cache_dir: PathBuf::from(&c.cache_dir),
        cache_max_bytes: c.cache_max_gib.saturating_mul(1 << 30),
        cache_min_free_bytes: c.cache_min_free_gib.saturating_mul(1 << 30),
        cache_idle_ttl: Duration::from_secs(c.cache_idle_ttl_s),
        sweep_interval: SWEEP_INTERVAL,
        source_max_bytes: c.source_max_mib.saturating_mul(MIB),
        segment_seconds: c.segment_s,
        max_sessions: usize::try_from(c.max_sessions).unwrap_or(usize::MAX),
        restart_gap_segments: c.restart_gap_segments,
        ahead_segments: c.ahead_segments,
        session_idle: Duration::from_secs(c.session_idle_s),
        session_ttl: Duration::from_secs(c.session_ttl_s),
        manifest_wait: Duration::from_secs(c.manifest_wait_s),
        segment_wait: Duration::from_secs(c.segment_wait_s),
        max_box_bytes: c.max_box_mib.saturating_mul(MIB),
        max_segment_bytes: c.max_segment_mib.saturating_mul(MIB),
        copy_max_segment_s: c.copy_max_segment_s,
        threads_per_session: c.threads_per_session,
        cpu_rt_factor: c.cpu_rt_factor,
        address_space_mib: u32::try_from(c.address_space_mib).unwrap_or(u32::MAX),
        gpu_address_space_mib: u32::try_from(c.gpu_address_space_mib).unwrap_or(u32::MAX),
        nice: i32::try_from(c.nice).unwrap_or(19),
    }
}

/// The routes over `playback`, behind `secret` whatever `auth.compat_routes_require_secret`
/// says.
pub fn router(playback: Arc<Playback>, secret: Secret) -> Router {
    let s = playback.settings();
    let wait = s.manifest_wait.max(s.segment_wait) + Duration::from_secs(5);
    Router::new()
        .route("/v1/playback/sessions/{sid}", put(open).delete(close))
        .route("/v1/playback/renders/{sid}", put(open_render).get(render))
        .route("/v1/playback/sessions/{sid}/main.m3u8", get(playlist))
        .route("/v1/playback/sessions/{sid}/init.mp4", get(init))
        .route("/v1/playback/sessions/{sid}/seg/{segment}", get(segment))
        .route("/v1/playback/files/{file_uuid}", delete(purge))
        .route("/v1/playback/status", get(status))
        .with_state(playback)
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            wait,
        ))
        .layer(middleware::from_fn_with_state(
            secret,
            crate::http::require_secret,
        ))
}

/// A session request.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct OpenBody {
    file_uuid: String,
    source_url: String,
    route: String,
    /// The track the viewer chose (`-map 0:a:N?`); `null` or absent is the first, as the backend's
    /// `media_file.audio_stream_index` NULL means for every upload that never chose one.
    #[serde(default)]
    audio_stream_index: Option<u32>,
    max_height: u32,
    video_encoder: String,
}

fn code(status: StatusCode, code: &'static str) -> Response {
    with_body(status, serde_json::json!({ "code": code }))
}

fn with_body(status: StatusCode, body: serde_json::Value) -> Response {
    let mut r = (status, Json(body)).into_response();
    if status == StatusCode::SERVICE_UNAVAILABLE {
        r.headers_mut()
            .insert(header::RETRY_AFTER, HeaderValue::from_static("2"));
    }
    r
}

fn error(e: &PlaybackError) -> Response {
    match e {
        PlaybackError::NotFound => code(StatusCode::NOT_FOUND, "not_found"),
        // The backend reads `code`; `reason` says what is taken (sessions, disk, encoder).
        PlaybackError::Busy(reason) => with_body(
            StatusCode::SERVICE_UNAVAILABLE,
            serde_json::json!({ "code": "playback_busy", "reason": reason.as_str() }),
        ),
        PlaybackError::NotReady => code(StatusCode::SERVICE_UNAVAILABLE, "playback_preparing"),
        PlaybackError::TooLarge => code(StatusCode::PAYLOAD_TOO_LARGE, "playback_too_large"),
        PlaybackError::Failed(why) => {
            tracing::warn!(error = %why, "playback failed");
            code(StatusCode::UNPROCESSABLE_ENTITY, "playback_failed")
        }
    }
}

fn session_id(sid: &str) -> Option<String> {
    FileKey::parse(sid).map(|k| k.as_str().to_owned())
}

async fn open(
    State(pb): State<Arc<Playback>>,
    Path(sid): Path<String>,
    Json(body): Json<OpenBody>,
) -> Response {
    open_session(&pb, &sid, body, false)
}

async fn open_render(
    State(pb): State<Arc<Playback>>,
    Path(sid): Path<String>,
    Json(body): Json<OpenBody>,
) -> Response {
    open_session(&pb, &sid, body, true)
}

fn open_session(pb: &Arc<Playback>, sid: &str, body: OpenBody, render: bool) -> Response {
    let (Some(sid), Some(file), Some(route), Some(encoder)) = (
        session_id(sid),
        FileKey::parse(&body.file_uuid),
        Route::parse(&body.route),
        EncoderPolicy::parse(&body.video_encoder),
    ) else {
        return code(StatusCode::UNPROCESSABLE_ENTITY, "bad_request");
    };
    if !(144..=4320).contains(&body.max_height) {
        return code(StatusCode::UNPROCESSABLE_ENTITY, "bad_request");
    }
    let request = OpenRequest {
        file,
        source_url: body.source_url,
        rendition: Rendition {
            route,
            audio_stream: body.audio_stream_index.unwrap_or(0),
            max_height: body.max_height,
            pipeline: PlaybackPipeline::Cpu,
        },
        encoder,
        render,
    };
    match pb.open(&sid, request) {
        Ok(SessionState::Preparing) => (
            StatusCode::ACCEPTED,
            Json(serde_json::json!({ "state": "preparing" })),
        )
            .into_response(),
        Ok(SessionState::Ready { segment_count }) => (
            StatusCode::ACCEPTED,
            Json(serde_json::json!({ "state": "ready", "segment_count": segment_count })),
        )
            .into_response(),
        Err(e) => error(&e),
    }
}

async fn render(State(pb): State<Arc<Playback>>, Path(sid): Path<String>) -> Response {
    let Some(sid) = session_id(&sid) else {
        return code(StatusCode::NOT_FOUND, "not_found");
    };
    let body = match pb.render_status(&sid).await {
        Ok(RenderStatus::Preparing) => serde_json::json!({ "state": "preparing" }),
        Ok(RenderStatus::Waiting) => serde_json::json!({ "state": "waiting" }),
        Ok(RenderStatus::Rendering { done, total }) => {
            serde_json::json!({ "state": "rendering", "done": done, "total": total })
        }
        Ok(RenderStatus::Done { total }) => {
            serde_json::json!({ "state": "done", "done": total, "total": total })
        }
        Ok(RenderStatus::Failed(why)) => {
            tracing::warn!(error = %why, "playback render failed");
            serde_json::json!({ "state": "failed" })
        }
        Err(e) => return error(&e),
    };
    Json(body).into_response()
}

async fn playlist(State(pb): State<Arc<Playback>>, Path(sid): Path<String>) -> Response {
    let Some(sid) = session_id(&sid) else {
        return code(StatusCode::NOT_FOUND, "not_found");
    };
    match pb.playlist(&sid).await {
        Ok(text) => (
            [
                (header::CONTENT_TYPE, "application/vnd.apple.mpegurl"),
                (header::CACHE_CONTROL, "no-store"),
            ],
            text,
        )
            .into_response(),
        Err(e) => error(&e),
    }
}

async fn init(
    State(pb): State<Arc<Playback>>,
    Path(sid): Path<String>,
    request: Request,
) -> Response {
    let Some(sid) = session_id(&sid) else {
        return code(StatusCode::NOT_FOUND, "not_found");
    };
    match pb.init(&sid).await {
        Ok(path) => serve(path, "video/mp4", request).await,
        Err(e) => error(&e),
    }
}

async fn segment(
    State(pb): State<Arc<Playback>>,
    Path((sid, segment)): Path<(String, String)>,
    request: Request,
) -> Response {
    let n = segment
        .strip_suffix(".m4s")
        .and_then(|n| n.parse::<u32>().ok());
    let (Some(sid), Some(n)) = (session_id(&sid), n) else {
        return code(StatusCode::NOT_FOUND, "not_found");
    };
    match pb.segment(&sid, n).await {
        // The IANA-registered media type of an ISO BMFF media segment.
        Ok(path) => serve(path, "video/iso.segment", request).await,
        Err(e) => error(&e),
    }
}

/// Serves a finished cache file with its `Range` handling.
async fn serve(path: PathBuf, mime: &'static str, request: Request) -> Response {
    let Ok(mime) = mime.parse::<mime::Mime>() else {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    };
    match ServeFile::new_with_mime(path, &mime).oneshot(request).await {
        Ok(r) => r.into_response(),
        Err(never) => match never {},
    }
}

async fn close(State(pb): State<Arc<Playback>>, Path(sid): Path<String>) -> StatusCode {
    if let Some(sid) = session_id(&sid) {
        pb.close(&sid);
    }
    StatusCode::NO_CONTENT
}

async fn purge(State(pb): State<Arc<Playback>>, Path(file): Path<String>) -> Response {
    let Some(file) = FileKey::parse(&file) else {
        return StatusCode::NO_CONTENT.into_response();
    };
    match pb.purge(&file).await {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => {
            tracing::error!(error = %e, file = file.as_str(), "playback cache purge failed");
            StatusCode::INTERNAL_SERVER_ERROR.into_response()
        }
    }
}

async fn status(State(pb): State<Arc<Playback>>) -> Json<serde_json::Value> {
    let s = pb.status();
    Json(serde_json::json!({
        "sessions": s.sessions,
        "jobs": s.jobs,
        "cache_bytes": s.cache_bytes,
        "cache_max_bytes": pb.settings().cache_max_bytes,
    }))
}
