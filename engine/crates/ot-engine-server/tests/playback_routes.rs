//! The playback routes over a fake media child: the secret is always required, a session opens
//! and serves its playlist and a ranged segment, a full engine answers busy with `Retry-After`,
//! bad ids are refused (docs/design/v080_media_playback_plan.md section 9, "engine unit").

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::Path;
use std::sync::Arc;

use axum::Router;
use axum::body::Body;
use axum::http::{Request, StatusCode, header};
use http_body_util::BodyExt as _;
use ot_engine_audio::ffmpeg::args::PlaybackSpec;
use ot_engine_playback::backend::{BackendError, ChildOutput, JobLimits, MediaBackend, Probe};
use ot_engine_playback::service::Playback;
use ot_engine_server::http::playback::{router, settings};
use ot_engine_server::secret::Secret;
use tokio::io::AsyncWriteExt as _;
use tower::ServiceExt as _;

const SECRET: &str = "a-test-secret-of-sufficient-length-0123456789";
/// 11 s, 2 s segments, written with the playback argv (ot-engine-playback/tests/splitter.rs).
const VIDEO: &[u8] = include_bytes!("../../ot-engine-playback/tests/fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";
const SID: &str = "5d0c0a9e-1b2c-4d3e-8f40-0a1b2c3d4e5f";

struct Fake;

#[async_trait::async_trait]
impl MediaBackend for Fake {
    async fn fetch(&self, _: &str, dest: &Path, _: u64) -> Result<u64, BackendError> {
        tokio::fs::write(dest, b"source").await.unwrap();
        Ok(6)
    }

    fn free_bytes(&self, _: &Path) -> std::io::Result<u64> {
        Ok(u64::MAX)
    }

    async fn probe(&self, _: &Path) -> Result<Probe, BackendError> {
        Ok(Probe {
            duration_s: 11.0,
            has_video: true,
            video_codec: Some(ot_engine_playback::backend::VideoCodec::H264),
            pix_fmt: None,
            resolution: Some((1280, 720)),
            audio_streams: 1,
        })
    }

    async fn start(
        &self,
        _: &Path,
        _: &PlaybackSpec,
        _: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        let (reader, mut writer) = tokio::io::duplex(64 << 10);
        tokio::spawn(async move { writer.write_all(VIDEO).await });
        Ok(Box::new(reader))
    }

    async fn scan_keyframes(&self, _: &Path, _: JobLimits) -> Result<ChildOutput, BackendError> {
        Err(BackendError::Start("no scan in this test".into()))
    }
}

async fn app(dir: &Path, max_sessions: u32) -> Router {
    let inputs = ot_engine_config::LoadInputs {
        operator_file: None,
        env: &ot_engine_config::MapEnv::new([]),
        gpu: None,
    };
    let mut config = ot_engine_config::load(&inputs).unwrap().config.playback;
    config.cache_dir = dir.to_string_lossy().into_owned();
    config.segment_s = 2;
    config.max_sessions = max_sessions;
    let playback = Playback::new(settings(&config), Arc::new(Fake)).unwrap();
    router(
        Arc::new(playback),
        Secret::from_bytes(SECRET.as_bytes()).unwrap(),
    )
}

fn request(method: &str, uri: &str, body: Option<serde_json::Value>) -> Request<Body> {
    let mut r = Request::builder()
        .method(method)
        .uri(uri)
        .header(header::AUTHORIZATION, format!("Bearer {SECRET}"));
    let body = match body {
        Some(json) => {
            r = r.header(header::CONTENT_TYPE, "application/json");
            Body::from(json.to_string())
        }
        None => Body::empty(),
    };
    r.body(body).unwrap()
}

fn open_body(file: &str) -> serde_json::Value {
    serde_json::json!({
        "file_uuid": file,
        "source_url": "http://minio:9000/bucket/key?X-Amz-Signature=x",
        "route": "hls_video",
        "audio_stream_index": 0,
        "max_height": 720,
        "video_encoder": "cpu",
    })
}

/// The body the backend sends for an upload that never chose an audio track
/// (`SessionSpec.audio_stream_index` is `None`): `backend/tests/unit/test_engine_playback_contract.py`
/// asserts it builds exactly this file, so the two sides cannot drift apart again.
fn backend_default_track_body() -> serde_json::Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/playback/session_open_default_track.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

async fn send(app: &Router, r: Request<Body>) -> (StatusCode, axum::http::HeaderMap, Vec<u8>) {
    let response = app.clone().oneshot(r).await.unwrap();
    let (parts, body) = response.into_parts();
    let bytes = body.collect().await.unwrap().to_bytes().to_vec();
    (parts.status, parts.headers, bytes)
}

#[tokio::test]
async fn every_playback_route_refuses_a_call_without_the_secret() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path(), 2).await;
    for (method, uri) in [
        ("PUT", format!("/v1/playback/sessions/{SID}")),
        ("GET", format!("/v1/playback/sessions/{SID}/main.m3u8")),
        ("GET", format!("/v1/playback/sessions/{SID}/seg/0.m4s")),
        ("DELETE", format!("/v1/playback/files/{FILE}")),
        ("GET", "/v1/playback/status".to_owned()),
    ] {
        let r = Request::builder()
            .method(method)
            .uri(&uri)
            .body(Body::empty())
            .unwrap();
        let (status, _, _) = send(&app, r).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED, "{method} {uri}");
    }
}

#[tokio::test]
async fn a_session_the_backend_opens_without_a_chosen_audio_track_is_accepted() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path(), 2).await;
    let body = backend_default_track_body();
    assert!(
        body["audio_stream_index"].is_null(),
        "the fixture is the null case"
    );
    let (status, _, answer) = send(
        &app,
        request("PUT", &format!("/v1/playback/sessions/{SID}"), Some(body)),
    )
    .await;
    assert_eq!(
        status,
        StatusCode::ACCEPTED,
        "{}",
        String::from_utf8_lossy(&answer)
    );
}

#[tokio::test]
async fn a_session_serves_its_playlist_and_a_ranged_segment() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path(), 2).await;
    let base = format!("/v1/playback/sessions/{SID}");
    let (status, _, body) = send(&app, request("PUT", &base, Some(open_body(FILE)))).await;
    assert_eq!(status, StatusCode::ACCEPTED);
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&body).unwrap()["state"],
        "preparing"
    );
    let (status, headers, body) =
        send(&app, request("GET", &format!("{base}/main.m3u8"), None)).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        headers[header::CONTENT_TYPE],
        "application/vnd.apple.mpegurl"
    );
    assert!(
        String::from_utf8(body)
            .unwrap()
            .ends_with("seg/5.m4s\n#EXT-X-ENDLIST\n")
    );
    let (status, _, init) = send(&app, request("GET", &format!("{base}/init.mp4"), None)).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(&init[4..8], b"ftyp");
    let mut ranged = request("GET", &format!("{base}/seg/1.m4s"), None);
    ranged
        .headers_mut()
        .insert(header::RANGE, "bytes=0-7".parse().unwrap());
    let (status, headers, body) = send(&app, ranged).await;
    assert_eq!(status, StatusCode::PARTIAL_CONTENT);
    assert_eq!(headers[header::CONTENT_TYPE], "video/iso.segment");
    assert_eq!(&body[4..8], b"moof");
    let (status, _, _) = send(&app, request("GET", &format!("{base}/seg/6.m4s"), None)).await;
    assert_eq!(status, StatusCode::NOT_FOUND, "past the last segment");
    let (status, _, body) = send(&app, request("GET", "/v1/playback/status", None)).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&body).unwrap()["sessions"],
        1
    );
    let (status, _, _) = send(
        &app,
        request("DELETE", &format!("/v1/playback/files/{FILE}"), None),
    )
    .await;
    assert_eq!(status, StatusCode::NO_CONTENT);
    assert!(!dir.path().join(FILE).exists());
}

#[tokio::test]
async fn a_full_engine_answers_busy_with_retry_after() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path(), 1).await;
    let base = format!("/v1/playback/sessions/{SID}");
    send(&app, request("PUT", &base, Some(open_body(FILE)))).await;
    let (status, _, _) = send(&app, request("GET", &format!("{base}/seg/0.m4s"), None)).await;
    assert_eq!(status, StatusCode::OK);
    let other = "6d0c0a9e-1b2c-4d3e-8f40-0a1b2c3d4e5f";
    let (status, headers, body) = send(
        &app,
        request(
            "PUT",
            &format!("/v1/playback/sessions/{other}"),
            Some(open_body("0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a02")),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(headers[header::RETRY_AFTER], "2");
    let body = serde_json::from_slice::<serde_json::Value>(&body).unwrap();
    assert_eq!(body["code"], "playback_busy");
    assert_eq!(body["reason"], "sessions", "what is taken");
}

#[tokio::test]
async fn ids_that_are_not_uuids_are_refused() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path(), 2).await;
    let (status, _, _) = send(
        &app,
        request(
            "PUT",
            "/v1/playback/sessions/..%2F..%2Fetc",
            Some(open_body(FILE)),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    let (status, _, _) = send(
        &app,
        request(
            "PUT",
            &format!("/v1/playback/sessions/{SID}"),
            Some(open_body("../x")),
        ),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    let (status, _, _) = send(
        &app,
        request(
            "GET",
            &format!("/v1/playback/sessions/{SID}/seg/x.m4s"),
            None,
        ),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}
