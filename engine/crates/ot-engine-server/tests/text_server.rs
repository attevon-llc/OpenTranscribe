//! The `Text` service through the real server, in both deployment shapes: one engine serving
//! every role (`text.roles = ["all"]`) and one serving only embeddings (`["text.embed"]`).
//! Fake backends; no GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "tests; a failed unwrap is a failed test"
)]

mod common;

use std::net::SocketAddr;
use std::path::Path;
use std::sync::Arc;

use common::{Bearer, Engine, SECRET, admin, settings, start_registering};
use ot_engine_config::TextRole;
use ot_engine_proto::v1 as pb;
use ot_engine_server::settings::Settings;
use ot_engine_text::fake::{self, FakeEmbedder, Gate};
use ot_engine_text::{Backends, Role};
use serde_json::Value;
use tonic::Code;
use tonic::service::interceptor::InterceptedService;
use tonic::transport::Channel;
use tonic_types::StatusExt;

type TextClient = pb::text_service_client::TextServiceClient<InterceptedService<Channel, Bearer>>;

fn with_roles(roles: &[TextRole]) -> Settings {
    let mut s = settings();
    s.config.text.roles = roles.to_vec();
    s
}

async fn engine(roles: &[TextRole], backends: Backends) -> Engine {
    start_registering(with_roles(roles), move |ctx, c| {
        ot_engine_server::text::install(ctx, c, backends)
    })
    .await
}

async fn text(e: &Engine) -> TextClient {
    pb::text_service_client::TextServiceClient::with_interceptor(e.channel().await, Bearer(SECRET))
}

async fn features(e: &Engine) -> Vec<String> {
    let reply = admin(e)
        .await
        .capacity(pb::CapacityRequest {})
        .await
        .unwrap()
        .into_inner();
    reply
        .features
        .into_iter()
        .filter(|f| f.starts_with("text."))
        .collect()
}

fn classify(texts: Vec<String>) -> pb::ClassifyRequest {
    pb::ClassifyRequest {
        model_id: "fake/toxic".into(),
        texts,
        priority: pb::Priority::Bulk.into(),
        required_features: vec!["text.classify".into()],
        ..Default::default()
    }
}

fn embed(texts: &[&str]) -> pb::EmbedTextRequest {
    pb::EmbedTextRequest {
        model_id: "fake/embed".into(),
        texts: texts.iter().map(|t| (*t).to_owned()).collect(),
        priority: pb::Priority::Interactive.into(),
        required_features: vec!["text.embed".into()],
        ..Default::default()
    }
}

fn reason(s: &tonic::Status) -> String {
    s.get_details_error_info()
        .map(|i| i.reason)
        .unwrap_or_default()
}

/// POST `body` as JSON over HTTP/1.1; returns status, `Retry-After` and the body.
async fn http_post(addr: SocketAddr, path: &str, body: &str) -> (u16, Option<String>, String) {
    use http_body_util::{BodyExt, Full};
    use hyper::body::Bytes;
    let stream = tokio::net::TcpStream::connect(addr).await.unwrap();
    let (mut sender, conn) =
        hyper::client::conn::http1::handshake(hyper_util::rt::TokioIo::new(stream))
            .await
            .unwrap();
    tokio::spawn(conn);
    let req = hyper::Request::post(path)
        .header("host", addr.to_string())
        .header("content-type", "application/json")
        .header("authorization", format!("Bearer {SECRET}"))
        .body(Full::new(Bytes::from(body.to_owned())))
        .unwrap();
    let resp = sender.send_request(req).await.unwrap();
    let status = resp.status().as_u16();
    let retry = resp
        .headers()
        .get("retry-after")
        .map(|v| v.to_str().unwrap().to_owned());
    let body = resp.into_body().collect().await.unwrap().to_bytes();
    (status, retry, String::from_utf8_lossy(&body).into_owned())
}

fn fixture(name: &str) -> Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/openai")
        .join(name);
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

#[tokio::test]
async fn all_roles_in_one_engine_advertise_and_serve_every_capability() {
    let mut e = engine(&[TextRole::All], fake::all()).await;
    let mut want: Vec<String> = Role::ALL.iter().map(|r| r.feature().to_owned()).collect();
    want.sort();
    assert_eq!(features(&e).await, want);

    let mut t = text(&e).await;
    let c = t
        .classify(classify(vec!["ok!".into()]))
        .await
        .unwrap()
        .into_inner();
    assert_eq!(c.model_revision, "rev-fake/toxic");
    assert!((c.items[0].scores["toxic"] - 1.0 / 3.0).abs() < 1e-12);

    let v = t.embed_text(embed(&["Zoë"])).await.unwrap().into_inner();
    assert_eq!(v.vectors[0].values, [3.0, 2.0, 1.0, 1.0]);

    let r = t
        .rerank(pb::RerankRequest {
            model_id: "fake/rerank".into(),
            query: "a".into(),
            passages: vec!["a".into(), "b".into()],
            priority: pb::Priority::Interactive.into(),
            ..Default::default()
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(r.logits, [1.0, 0.0]);

    let n = t
        .ner(pb::NerRequest {
            model_id: "fake/ner".into(),
            texts: vec!["東京 Zoë".into()],
            labels: vec!["Zoë".into()],
            threshold: 0.5,
            priority: pb::Priority::Bulk.into(),
            ..Default::default()
        })
        .await
        .unwrap()
        .into_inner();
    let span = &n.items[0].spans[0];
    assert_eq!((span.start, span.end, span.entity.as_str()), (3, 6, "Zoë"));

    let p = t
        .detect_pii(pb::DetectPiiRequest {
            texts: vec!["é a@b.c".into()],
            language: "en".into(),
            priority: pb::Priority::Bulk.into(),
            ..Default::default()
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(p.pii_revision, "fake-pii-1");
    assert_eq!((p.items[0].spans[0].start, p.items[0].spans[0].end), (2, 7));

    let s = t
        .sentences(pb::SentencesRequest {
            texts: vec!["A. B".into()],
            language: "en".into(),
            priority: pb::Priority::Bulk.into(),
            ..Default::default()
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(s.items[0].sentences.len(), 2);

    let (status, _, _) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":"x","model":"fake/embed"}"#,
    )
    .await;
    assert_eq!(status, 200);
    e.shutdown();
}

#[tokio::test]
async fn an_embed_only_engine_serves_embeddings_and_refuses_other_roles() {
    let mut e = engine(&[TextRole::Embed], fake::all()).await;
    assert_eq!(features(&e).await, ["text.embed"]);

    let mut t = text(&e).await;
    assert!(t.embed_text(embed(&["a"])).await.is_ok());

    // With required_features: refused by the feature check.
    let s = t.classify(classify(vec!["a".into()])).await.unwrap_err();
    assert_eq!(s.code(), Code::FailedPrecondition);
    assert_eq!(reason(&s), "ERROR_REASON_UNKNOWN_FEATURE");
    // Without them (an older client): refused by the role check, same status and reason.
    let mut req = classify(vec!["a".into()]);
    req.required_features.clear();
    let s = t.classify(req).await.unwrap_err();
    assert_eq!(s.code(), Code::FailedPrecondition);
    assert_eq!(reason(&s), "ERROR_REASON_UNKNOWN_FEATURE");

    let (status, _, body) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":["a"],"model":"fake/embed"}"#,
    )
    .await;
    assert_eq!(status, 200, "{body}");
    e.shutdown();
}

#[tokio::test]
async fn a_named_role_this_build_cannot_serve_leaves_the_engine_not_ready() {
    let mut e = engine(&[TextRole::Embed], Backends::default()).await;
    let (status, body) = common::http_get(e.http, "/readyz", None).await;
    assert_eq!(status, 503);
    assert!(body.contains("text.embed"), "{body}");
    e.shutdown();
}

#[tokio::test]
async fn no_backends_and_all_roles_serve_no_text_feature() {
    let mut e = engine(&[TextRole::All], Backends::default()).await;
    assert!(features(&e).await.is_empty());
    let (status, _) = common::http_get(e.http, "/readyz", None).await;
    assert_eq!(status, 200);
    e.shutdown();
}

#[tokio::test]
async fn bounds_models_and_classes_reach_the_wire_with_their_codes() {
    let mut e = engine(&[TextRole::All], fake::all()).await;
    let mut t = text(&e).await;

    let s = t
        .classify(classify(vec!["a".into(); 65]))
        .await
        .unwrap_err();
    assert_eq!(s.code(), Code::InvalidArgument, "{s:?}");
    assert!(t.classify(classify(vec!["a".into(); 64])).await.is_ok());

    let mut req = embed(&["a"]);
    req.model_id = "other/model".into();
    let s = t.embed_text(req).await.unwrap_err();
    assert_eq!(s.code(), Code::FailedPrecondition);
    assert_eq!(reason(&s), "ERROR_REASON_MODEL_NOT_SERVED");

    let mut req = embed(&["a"]);
    req.priority = pb::Priority::Unspecified.into();
    assert_eq!(
        t.embed_text(req).await.unwrap_err().code(),
        Code::InvalidArgument
    );

    let mut req = embed(&["a"]);
    req.required_features.push("text.future".into());
    let s = t.embed_text(req).await.unwrap_err();
    assert_eq!(s.code(), Code::FailedPrecondition);
    assert_eq!(reason(&s), "ERROR_REASON_UNKNOWN_FEATURE");
    e.shutdown();
}

/// The request the backend's remote provider sends, and the reply and `/info` it parses: the
/// same files `backend/tests/unit/embeddings/test_engine_openai_embeddings_shape.py` feeds the provider.
#[tokio::test]
async fn openai_embeddings_match_the_backend_provider_fixtures() {
    let mut e = engine(&[TextRole::Embed], fake::all()).await;
    let request = fixture("embeddings_request.json");
    let (status, _, body) = http_post(e.http, "/v1/embeddings", &request.to_string()).await;
    assert_eq!(status, 200, "{body}");
    let reply: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(reply, fixture("embeddings_reply.json"));

    let (status, body) = common::http_get(e.http, "/info", Some(&format!("Bearer {SECRET}"))).await;
    assert_eq!(status, 200);
    let mut info: Value = serde_json::from_str(&body).unwrap();
    // The version moves with every release; the fixture pins the rest.
    assert!(info["version"].is_string());
    info.as_object_mut().unwrap().remove("version");
    assert_eq!(info, fixture("info_reply.json"));
    e.shutdown();
}

#[tokio::test]
async fn openai_errors_use_openai_shapes_and_status_codes() {
    let mut e = engine(&[TextRole::Embed], fake::all()).await;
    let many: Vec<String> = vec!["a".into(); 65];
    let body = serde_json::json!({"input": many, "model": "fake/embed"}).to_string();
    let (status, _, body) = http_post(e.http, "/v1/embeddings", &body).await;
    assert_eq!(status, 400);
    let v: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(v["error"]["type"], "invalid_request_error");

    let (status, _, body) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":["a"],"model":"text-embedding-3-small"}"#,
    )
    .await;
    assert_eq!(status, 404);
    let v: Value = serde_json::from_str(&body).unwrap();
    assert_eq!(v["error"]["code"], "model_not_found");

    let (status, _, _) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":[[1,2,3]],"model":"fake/embed"}"#,
    )
    .await;
    assert_eq!(status, 400);
    let (status, _, _) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":["a"],"model":"fake/embed","encoding_format":"base64"}"#,
    )
    .await;
    assert_eq!(status, 400);
    e.shutdown();
}

/// OpenAI clients send `user` (their end-user id). The engine has no use for it and must not
/// refuse a request that carries it.
#[tokio::test]
async fn an_embeddings_request_may_carry_openais_user_field() {
    let mut e = engine(&[TextRole::Embed], fake::all()).await;
    let (status, _, body) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":["a"],"model":"fake/embed","user":"end-user-1"}"#,
    )
    .await;
    assert_eq!(status, 200, "{body}");
    e.shutdown();
}

#[tokio::test]
async fn a_full_embedding_queue_answers_429_with_retry_after() {
    let gate = Gate::closed();
    let backends = Backends {
        embedders: vec![Arc::new(FakeEmbedder::gated(
            "fake/embed",
            Arc::clone(&gate),
        ))],
        ..Backends::default()
    };
    let mut s = with_roles(&[TextRole::Embed]);
    s.config.text.queue_size = 1;
    s.config.text.workers = 1;
    let mut e = start_registering(s, move |ctx, c| {
        ot_engine_server::text::install(ctx, c, backends)
    })
    .await;
    let body = r#"{"input":["a"],"model":"fake/embed"}"#;
    // One runs, one waits in the interactive class; the third is refused.
    let http = e.http;
    let first = tokio::spawn(async move { http_post(http, "/v1/embeddings", body).await });
    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    let second = tokio::spawn(async move { http_post(http, "/v1/embeddings", body).await });
    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    let (status, retry, body3) = http_post(http, "/v1/embeddings", body).await;
    assert_eq!(status, 429, "{body3}");
    assert!(retry.unwrap().parse::<u64>().unwrap() >= 1);
    gate.open();
    assert_eq!(first.await.unwrap().0, 200);
    assert_eq!(second.await.unwrap().0, 200);
    e.shutdown();
}

/// The native backends of the tiny models (classifier, cross-encoder, embedder) on the host,
/// through the registry, the batcher and the runner, as the production registration builds
/// them for the roles `roles` serves.
fn native(roles: &[TextRole], root: &Path) -> Backends {
    use ot_engine_text::fake::tiny;
    use ot_engine_text::native::{HostPlacement, build};
    let (pool, _, _) = tiny::pool(
        Arc::new(HostPlacement),
        std::time::Duration::from_millis(1),
        16,
    );
    let sets = tiny::sets(
        root,
        &[
            (Role::Classify, tiny::CLASSIFIER),
            (Role::Rerank, tiny::CROSS_ENCODER),
            (Role::Embed, tiny::EMBEDDER),
        ],
    )
    .unwrap();
    let (backends, skipped) = build(
        Some(&pool),
        &sets,
        &ot_engine_text::RoleSelection::from_config(roles),
    );
    assert!(skipped.is_empty(), "{skipped:?}");
    backends
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn native_encoders_serve_all_roles_in_one_engine() {
    let root = tempfile::tempdir().unwrap();
    let mut e = engine(&[TextRole::All], native(&[TextRole::All], root.path())).await;
    assert_eq!(
        features(&e).await,
        ["text.classify", "text.embed", "text.rerank"]
    );
    let mut t = text(&e).await;
    let mut req = classify(vec!["t4 t5".into(), "t6".into()]);
    req.model_id = "tiny/bert-cls".into();
    let c = t.classify(req).await.unwrap().into_inner();
    assert_eq!(c.model_revision, "rev-bert-cls");
    assert_eq!(c.items.len(), 2);
    assert_eq!(c.items[0].scores.len(), 3, "every label");

    let r = t
        .rerank(pb::RerankRequest {
            model_id: "tiny/bert-ce".into(),
            query: "t5".into(),
            passages: vec!["t5 t6".into(), "t9".into()],
            priority: pb::Priority::Interactive.into(),
            ..Default::default()
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(r.logits.len(), 2);

    let mut req = embed(&["t4 t5", "t7"]);
    req.model_id = "tiny/bert-st".into();
    let v = t.embed_text(req).await.unwrap().into_inner();
    assert_eq!(v.vectors.len(), 2);
    let norm: f32 = v.vectors[0].values.iter().map(|x| x * x).sum();
    assert!((norm - 1.0).abs() < 1e-5, "normalized: {norm}");

    let (status, _, body) = http_post(
        e.http,
        "/v1/embeddings",
        r#"{"input":["t4 t5"],"model":"tiny/bert-st"}"#,
    )
    .await;
    assert_eq!(status, 200, "{body}");
    e.shutdown();
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn a_native_embed_role_loads_and_serves_only_the_embedder() {
    let root = tempfile::tempdir().unwrap();
    let backends = native(&[TextRole::Embed], root.path());
    assert!(backends.classifiers.is_empty() && backends.rerankers.is_empty());
    let mut e = engine(&[TextRole::Embed], backends).await;
    assert_eq!(features(&e).await, ["text.embed"]);
    let mut t = text(&e).await;
    let mut req = embed(&["t4"]);
    req.model_id = "tiny/bert-st".into();
    assert_eq!(
        t.embed_text(req).await.unwrap().into_inner().vectors.len(),
        1
    );
    let mut req = classify(vec!["t4".into()]);
    req.model_id = "tiny/bert-cls".into();
    let s = t.classify(req).await.unwrap_err();
    assert_eq!(reason(&s), "ERROR_REASON_UNKNOWN_FEATURE");
    e.shutdown();
}
