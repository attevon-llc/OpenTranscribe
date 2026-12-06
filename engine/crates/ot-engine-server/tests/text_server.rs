//! The `Text` service through the real server, in both deployment shapes: one engine serving
//! every role (`text.roles = ["all"]`) and one serving only embeddings (`["text.embed"]`).
//! Fake backends; no GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "tests; a failed unwrap is a failed test"
)]

mod common;

use common::{Bearer, Engine, SECRET, admin, settings, start_registering};
use ot_engine_config::TextRole;
use ot_engine_proto::v1 as pb;
use ot_engine_server::settings::Settings;
use ot_engine_text::fake;
use ot_engine_text::{Backends, Role};
use tonic::Code;
use tonic::service::interceptor::InterceptedService;
use tonic::transport::Channel;
use tonic_types::StatusExt;

type TextClient = pb::text_client::TextClient<InterceptedService<Channel, Bearer>>;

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
    pb::text_client::TextClient::with_interceptor(e.channel().await, Bearer(SECRET))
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
        .detect_pii(pb::PiiRequest {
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
