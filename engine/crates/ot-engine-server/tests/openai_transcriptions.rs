//! `POST /v1/audio/transcriptions` through the real server and job registry, over a fake job
//! stage that reads the spooled upload and returns a fixed result: the request shapes and
//! response formats of OpenAI's "Create transcription", its error object, admission, the size
//! cap, and the internal secret. No GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "tests; a failed unwrap is a failed test"
)]

mod common;

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use common::{Engine, SECRET, http_send, settings, start_registering};
use ot_engine_core::dag::Pipeline;
use ot_engine_core::{JobCtx, Stage, StageError, StageName};
use ot_engine_proto::v1 as pb;
use serde_json::Value;
use tokio::sync::Semaphore;

const MODEL: &str = "whisper-large-v3-turbo";
const BOUNDARY: &str = "ot-test-boundary-7d3a";

/// What the fake stage saw of each job.
#[derive(Debug, Clone)]
struct Seen {
    path: PathBuf,
    bytes: Vec<u8>,
    asr: pb::AsrOptions,
    diarize: bool,
}

struct Golden {
    seen: Arc<Mutex<Vec<Seen>>>,
    gate: Option<Arc<Semaphore>>,
}

/// The result behind `backend/tests/fixtures/asr/openai_verbose_json_words.json`.
fn golden() -> pb::JobResult {
    let word = |w: &str, s: f64, e: f64| pb::Word {
        word: w.into(),
        start_s: s,
        end_s: e,
        probability: 0.9,
    };
    let turn = |s: f64, e: f64, who: &str| pb::DiarizeRecord {
        start_s: s,
        end_s: e,
        speaker: who.into(),
    };
    pb::JobResult {
        language: "en".into(),
        audio_duration_s: 2.0,
        segments: vec![
            pb::Segment {
                text: " hi there".into(),
                start_s: 0.0,
                end_s: 1.0,
                words: vec![word(" hi", 0.0, 0.4), word(" there", 0.5, 0.9)],
            },
            pb::Segment {
                text: " you".into(),
                start_s: 1.0,
                end_s: 2.0,
                words: vec![word(" you", 1.2, 1.8)],
            },
        ],
        diarize_records: vec![turn(0.0, 1.05, "SPEAKER_00"), turn(1.05, 2.0, "SPEAKER_01")],
        ..Default::default()
    }
}

impl Stage for Golden {
    type In = pb::SubmitRequest;
    type Out = pb::JobResult;

    fn name(&self) -> StageName {
        StageName::Asr
    }

    async fn run(
        &self,
        _ctx: &JobCtx,
        req: pb::SubmitRequest,
    ) -> Result<pb::JobResult, StageError> {
        if let Some(gate) = &self.gate
            && let Ok(p) = gate.acquire().await
        {
            p.forget();
        }
        let Some(pb::source::Location::ScratchPath(path)) =
            req.source.as_ref().and_then(|s| s.location.clone())
        else {
            return Err(StageError::Internal("no scratch path".into()));
        };
        let bytes = std::fs::read(&path).unwrap_or_default();
        self.seen.lock().unwrap().push(Seen {
            path: path.into(),
            bytes,
            asr: req.asr.clone().unwrap_or_default(),
            diarize: req.diarization.is_some_and(|d| d.enabled),
        });
        Ok(golden())
    }
}

struct Facade {
    e: Engine,
    seen: Arc<Mutex<Vec<Seen>>>,
    gate: Arc<Semaphore>,
    uploads: tempfile::TempDir,
}

async fn facade_with(max_upload_bytes: u64, gated: bool, budget_s: f64) -> Facade {
    facade_serving(max_upload_bytes, gated, budget_s, &[MODEL], |_| {}).await
}

async fn facade_serving(
    max_upload_bytes: u64,
    gated: bool,
    budget_s: f64,
    models: &[&str],
    configure: impl FnOnce(&mut ot_engine_server::settings::Settings),
) -> Facade {
    let uploads = tempfile::tempdir().unwrap();
    let mut s = settings();
    configure(&mut s);
    s.config.openai.upload_dir = Some(uploads.path().display().to_string());
    s.config.openai.max_upload_bytes = max_upload_bytes;
    s.admission.max_audio_seconds_in_flight = budget_s;
    let seen = Arc::new(Mutex::new(Vec::new()));
    let gate = Arc::new(Semaphore::new(0));
    let stage = Golden {
        seen: Arc::clone(&seen),
        gate: gated.then(|| Arc::clone(&gate)),
    };
    let e = start_registering(s, move |ctx, c| {
        c.job_pipeline = Some(Pipeline::builder(Arc::clone(ctx.metrics), stage, 4, 4).finish(4));
        c.features.extend(["jobs.asr", "jobs.diarize"]);
        c.transcription_models
            .extend(models.iter().map(|m| (*m).to_owned()));
        Ok(())
    })
    .await;
    Facade {
        e,
        seen,
        gate,
        uploads,
    }
}

async fn facade() -> Facade {
    facade_with(1 << 20, false, 72_000.0).await
}

/// A multipart form: text fields, then the file.
fn form(fields: &[(&str, &str)], file: &[u8]) -> Vec<u8> {
    let mut body = Vec::new();
    for (name, value) in fields {
        body.extend_from_slice(
            format!(
                "--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n"
            )
            .as_bytes(),
        );
    }
    body.extend_from_slice(
        format!(
            "--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n\
             Content-Type: audio/wav\r\n\r\n"
        )
        .as_bytes(),
    );
    body.extend_from_slice(file);
    body.extend_from_slice(format!("\r\n--{BOUNDARY}--\r\n").as_bytes());
    body
}

async fn post(f: &Facade, body: Vec<u8>, auth: bool) -> (u16, hyper::HeaderMap, Vec<u8>) {
    let content_type = format!("multipart/form-data; boundary={BOUNDARY}");
    let bearer = format!("Bearer {SECRET}");
    let mut headers = vec![("content-type", content_type.as_str())];
    if auth {
        headers.push(("authorization", bearer.as_str()));
    }
    http_send(f.e.http, "POST", "/v1/audio/transcriptions", body, &headers).await
}

fn json(bytes: &[u8]) -> Value {
    serde_json::from_slice(bytes).unwrap()
}

fn fixture() -> Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/asr/openai_verbose_json_words.json");
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn empty(dir: &Path) -> bool {
    std::fs::read_dir(dir).unwrap().next().is_none()
}

async fn spool_drained(dir: &Path) -> bool {
    // The upload is unlinked on the blocking pool as the request ends.
    for _ in 0..100 {
        if empty(dir) {
            return true;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    false
}

#[tokio::test]
async fn verbose_json_with_words_and_speakers_is_the_golden_fixture() {
    let f = facade().await;
    let body = form(
        &[
            ("model", MODEL),
            ("language", "en"),
            ("prompt", "Karpathy"),
            ("response_format", "verbose_json"),
            ("timestamp_granularities[]", "word"),
            ("timestamp_granularities[]", "segment"),
            ("temperature", "0"),
            ("diarize", "true"),
        ],
        b"RIFF-audio-bytes",
    );
    let (status, headers, reply) = post(&f, body, true).await;
    assert_eq!(status, 200, "{}", String::from_utf8_lossy(&reply));
    assert_eq!(headers["content-type"], "application/json");
    assert_eq!(json(&reply), fixture());
    let seen = f.seen.lock().unwrap()[0].clone();
    assert_eq!(
        seen.bytes, b"RIFF-audio-bytes",
        "the job read the streamed upload"
    );
    assert!(seen.path.starts_with(f.uploads.path()));
    assert_eq!(seen.asr.model, MODEL);
    assert_eq!(seen.asr.language, "en");
    assert_eq!(seen.asr.initial_prompt, "Karpathy");
    assert!(seen.asr.word_timestamps && seen.diarize);
    assert!(
        spool_drained(f.uploads.path()).await,
        "the upload is removed"
    );
}

#[tokio::test]
async fn diarized_json_carries_segment_speakers_and_x_diarization() {
    let f = facade().await;
    let body = form(
        &[("model", "whisper-1"), ("response_format", "diarized_json")],
        b"x",
    );
    let (status, _, reply) = post(&f, body, true).await;
    assert_eq!(status, 200, "{}", String::from_utf8_lossy(&reply));
    let v = json(&reply);
    assert_eq!(v["task"], "transcribe");
    assert_eq!(v["duration"], 2.0);
    assert_eq!(v["text"], "hi there you");
    let segs = v["segments"].as_array().unwrap();
    assert_eq!(segs[0]["type"], "transcript.text.segment");
    assert_eq!(
        (segs[0]["speaker"].as_str(), segs[1]["speaker"].as_str()),
        (Some("A"), Some("B"))
    );
    assert_eq!(v["x_diarization"]["segments"].as_array().unwrap().len(), 2);
    let seen = f.seen.lock().unwrap()[0].clone();
    assert_eq!(seen.asr.model, MODEL, "whisper-1 names the default model");
    assert!(seen.diarize, "diarized_json asks for diarization");
}

#[tokio::test]
async fn json_text_srt_and_vtt_are_served() {
    let f = facade().await;
    let cases = [
        ("json", "application/json", "{\"text\":\"hi there you\"}"),
        ("text", "text/plain; charset=utf-8", "hi there you"),
        (
            "srt",
            "text/plain; charset=utf-8",
            "1\n00:00:00,000 --> 00:00:01,000\nhi there\n\n2\n00:00:01,000 --> 00:00:02,000\nyou\n\n",
        ),
        (
            "vtt",
            "text/vtt; charset=utf-8",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhi there\n\n00:00:01.000 --> 00:00:02.000\nyou\n\n",
        ),
    ];
    for (format, content_type, want) in cases {
        let body = form(&[("model", MODEL), ("response_format", format)], b"x");
        let (status, headers, reply) = post(&f, body, true).await;
        assert_eq!(status, 200, "{format}");
        assert_eq!(headers["content-type"], content_type, "{format}");
        assert_eq!(String::from_utf8(reply).unwrap(), want, "{format}");
    }
}

#[tokio::test]
async fn unsupported_format_is_an_openai_error() {
    let f = facade().await;
    let cases = [
        (
            vec![("model", MODEL), ("response_format", "xml")],
            400,
            Some("response_format"),
        ),
        (vec![("model", "gpt-4o-transcribe")], 404, Some("model")),
        (vec![("response_format", "json")], 400, Some("model")),
        (
            vec![("model", MODEL), ("stream", "true")],
            400,
            Some("stream"),
        ),
        (
            vec![("model", MODEL), ("chunking_strategy", "auto")],
            400,
            Some("chunking_strategy"),
        ),
        (
            vec![("model", MODEL), ("timestamp_granularities[]", "char")],
            400,
            None,
        ),
    ];
    for (fields, want, param) in cases {
        let (status, _, reply) = post(&f, form(&fields, b"x"), true).await;
        assert_eq!(status, want, "{fields:?}");
        let error = &json(&reply)["error"];
        assert!(
            error["message"].is_string() && error["type"].is_string(),
            "{error}"
        );
        if let Some(p) = param {
            assert_eq!(error["param"], p, "{fields:?}");
        }
    }
    assert!(
        f.seen.lock().unwrap().is_empty(),
        "no refused request ran a job"
    );
    assert!(
        spool_drained(f.uploads.path()).await,
        "refused uploads are removed"
    );
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn busy_is_429_with_retry_after() {
    // The first job holds 3,600 s (the unknown-duration charge) of a 5,000 s budget.
    let f = facade_with(1 << 20, true, 5_000.0).await;
    let first_body = form(&[("model", MODEL)], b"x");
    let http = f.e.http;
    let held = tokio::spawn(async move {
        let content_type = format!("multipart/form-data; boundary={BOUNDARY}");
        let bearer = format!("Bearer {SECRET}");
        http_send(
            http,
            "POST",
            "/v1/audio/transcriptions",
            first_body,
            &[("content-type", &content_type), ("authorization", &bearer)],
        )
        .await
    });
    for _ in 0..200 {
        if f.e.readiness.is_ready() && !empty(f.uploads.path()) {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    let (status, headers, reply) = post(&f, form(&[("model", MODEL)], b"x"), true).await;
    f.gate.add_permits(1);
    assert_eq!(status, 429, "{}", String::from_utf8_lossy(&reply));
    assert!(
        headers["retry-after"]
            .to_str()
            .unwrap()
            .parse::<u64>()
            .unwrap()
            >= 1
    );
    assert_eq!(json(&reply)["error"]["type"], "rate_limit_error");
    assert_eq!(held.await.unwrap().0, 200);
}

#[tokio::test]
async fn oversize_is_413_and_never_reaches_a_job() {
    let f = facade_with(1024, false, 72_000.0).await;
    let (status, _, reply) = post(&f, form(&[("model", MODEL)], &vec![7_u8; 4096]), true).await;
    assert_eq!(status, 413, "{}", String::from_utf8_lossy(&reply));
    assert_eq!(json(&reply)["error"]["param"], "file");
    assert!(f.seen.lock().unwrap().is_empty());
    assert!(
        spool_drained(f.uploads.path()).await,
        "the partial upload is removed"
    );
}

#[tokio::test]
async fn missing_secret_is_401() {
    let f = facade().await;
    let (status, _, _) = post(&f, form(&[("model", MODEL)], b"x"), false).await;
    assert_eq!(status, 401);
    assert!(f.seen.lock().unwrap().is_empty());
}

#[tokio::test]
async fn models_lists_what_the_openai_routes_serve() {
    let mut s = settings();
    s.config.text.roles = vec![ot_engine_config::TextRole::Embed];
    let backends = ot_engine_text::Backends {
        embedders: vec![Arc::new(ot_engine_text::fake::FakeEmbedder::new(
            "org/embed",
        ))],
        ..ot_engine_text::Backends::default()
    };
    let e = start_registering(s, move |ctx, c| {
        c.transcription_models.push(MODEL.into());
        ot_engine_server::text::install(ctx, c, backends)
    })
    .await;
    let auth = format!("Bearer {SECRET}");
    let (status, list) = common::http_get(e.http, "/v1/models", Some(&auth)).await;
    assert_eq!(status, 200, "{list}");
    let list: Value = serde_json::from_str(&list).unwrap();
    assert_eq!(list["object"], "list");
    let ids: Vec<&str> = list["data"]
        .as_array()
        .unwrap()
        .iter()
        .map(|m| m["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, [MODEL, "org/embed"]);
    for m in list["data"].as_array().unwrap() {
        assert_eq!(m["object"], "model");
        assert_eq!(m["owned_by"], "ot-engine");
        assert!(m["created"].as_u64().unwrap() > 1_700_000_000, "{m}");
    }
    let (status, one) = common::http_get(e.http, "/v1/models/org/embed", Some(&auth)).await;
    assert_eq!(status, 200);
    assert_eq!(
        serde_json::from_str::<Value>(&one).unwrap()["id"],
        "org/embed"
    );
    let (status, missing) = common::http_get(e.http, "/v1/models/gpt-4o", Some(&auth)).await;
    assert_eq!(status, 404);
    let missing: Value = serde_json::from_str(&missing).unwrap();
    assert_eq!(missing["error"]["code"], "model_not_found");
    assert_eq!(common::http_get(e.http, "/v1/models", None).await.0, 401);
}

const RESTRICTED: &str = "whisper-crisperwhisper";

#[tokio::test]
async fn a_hosted_engine_lists_only_the_models_it_offers() {
    let f = facade_serving(1 << 20, false, 72_000.0, &[MODEL, RESTRICTED], |s| {
        s.config.catalog.profile = ot_engine_config::CatalogProfile::Hosted;
    })
    .await;
    let auth = format!("Bearer {SECRET}");
    let (status, list) = common::http_get(f.e.http, "/v1/models", Some(&auth)).await;
    assert_eq!(status, 200, "{list}");
    let list: Value = serde_json::from_str(&list).unwrap();
    let ids: Vec<&str> = list["data"]
        .as_array()
        .unwrap()
        .iter()
        .map(|m| m["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, [MODEL]);
    let (status, _) =
        common::http_get(f.e.http, &format!("/v1/models/{RESTRICTED}"), Some(&auth)).await;
    assert_eq!(status, 404);
}

#[tokio::test]
async fn a_self_hosted_engine_lists_every_model_it_serves() {
    let f = facade_serving(1 << 20, false, 72_000.0, &[MODEL, RESTRICTED], |_| {}).await;
    let auth = format!("Bearer {SECRET}");
    let (_, list) = common::http_get(f.e.http, "/v1/models", Some(&auth)).await;
    let list: Value = serde_json::from_str(&list).unwrap();
    assert_eq!(list["data"].as_array().unwrap().len(), 2, "{list}");
}

#[tokio::test]
async fn a_hosted_engine_refuses_a_model_whose_licence_forbids_commercial_use() {
    let f = facade_serving(1 << 20, false, 72_000.0, &[MODEL, RESTRICTED], |s| {
        s.config.catalog.profile = ot_engine_config::CatalogProfile::Hosted;
    })
    .await;
    let (status, _, reply) = post(&f, form(&[("model", RESTRICTED)], b"x"), true).await;
    assert_eq!(status, 403, "{}", String::from_utf8_lossy(&reply));
    let error = &json(&reply)["error"];
    assert_eq!(error["code"], "model_not_offered");
    assert_eq!(error["param"], "model");
    assert!(
        f.seen.lock().unwrap().is_empty(),
        "no job ran on the refused model"
    );
    let (status, _, reply) = post(&f, form(&[("model", MODEL)], b"x"), true).await;
    assert_eq!(status, 200, "{}", String::from_utf8_lossy(&reply));
}

#[tokio::test]
async fn a_self_hosted_engine_runs_the_same_restricted_model() {
    let f = facade_serving(1 << 20, false, 72_000.0, &[MODEL, RESTRICTED], |_| {}).await;
    let (status, _, reply) = post(&f, form(&[("model", RESTRICTED)], b"x"), true).await;
    assert_eq!(status, 200, "{}", String::from_utf8_lossy(&reply));
    assert_eq!(f.seen.lock().unwrap()[0].asr.model, RESTRICTED);
}
