//! The `Embed` service over gRPC.

use std::sync::Arc;

use ot_engine_proto::v1 as pb;
use tonic::Code;

use crate::common::{Bearer, SECRET};
use crate::harness::{CountingGender, DiarEngine, Options, start};

type Client = pb::embed_service_client::EmbedServiceClient<
    tonic::service::interceptor::InterceptedService<tonic::transport::Channel, Bearer>,
>;

async fn client(e: &DiarEngine) -> Client {
    pb::embed_service_client::EmbedServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    )
}

/// Seconds of a ramp: the fake backend's vector depends on the first sample of a window.
fn samples(seconds: f64) -> Vec<u8> {
    (0..(seconds * 16_000.0) as usize)
        .flat_map(|i| (1.0 + (i / 16_000) as f32).to_le_bytes())
        .collect()
}

fn span(s: f64, e: f64) -> pb::TimeSpan {
    pb::TimeSpan {
        start_s: s,
        end_s: e,
    }
}

fn item(id: &str, windows: Vec<pb::TimeSpan>) -> pb::EmbedItem {
    pb::EmbedItem {
        item_id: id.into(),
        windows,
    }
}

fn request(bytes: Vec<u8>, items: Vec<pb::EmbedItem>) -> pb::EmbedRequest {
    pb::EmbedRequest {
        input: Some(pb::embed_request::Input::SamplesF32le(bytes)),
        items,
        priority: pb::Priority::Interactive.into(),
        required_features: vec!["embed.windows".into(), "embed.quality".into()],
        ..Default::default()
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn items_come_back_in_request_order_with_quality_and_skips() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let req = request(
        samples(6.0),
        vec![
            item("a", vec![span(0.0, 1.0), span(3.0, 4.0)]),
            item("b", vec![span(1.0, 2.0)]),
            item("empty", vec![]),
            item("short", vec![span(0.0, 0.001)]),
            item("outside", vec![span(100.0, 101.0)]),
        ],
    );
    let reply = c.embed(req).await.expect("embed").into_inner();
    let ids: Vec<&str> = reply.vectors.iter().map(|v| v.item_id.as_str()).collect();
    assert_eq!(ids, ["a", "b", "empty", "short", "outside"]);
    let a = &reply.vectors[0];
    assert_eq!((a.vector.len(), a.windows_used), (256, 2));
    assert!(a.quality.is_some());
    let norm: f32 = a.vector.iter().map(|x| x * x).sum::<f32>().sqrt();
    assert!((norm - 1.0).abs() < 1e-5);
    let b = &reply.vectors[1];
    assert_eq!((b.windows_used, b.quality), (1, None));
    assert_eq!(reply.vectors[2].skipped(), pb::SkipReason::NoWindows);
    assert_eq!(reply.vectors[3].skipped(), pb::SkipReason::TooShort);
    assert_eq!(reply.vectors[4].skipped(), pb::SkipReason::OutOfRange);
    assert!(reply.vectors[2].vector.is_empty());
    let p = reply.provenance.expect("provenance");
    assert_eq!(p.embed_window_rule, "tile_to_10s");
    assert_eq!(p.diarization_provider, "ot-engine/speakrs");
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_recording_source_is_decoded_once_for_the_request() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let req = pb::EmbedRequest {
        input: Some(pb::embed_request::Input::Source(pb::Source {
            location: Some(pb::source::Location::ScratchPath("/audio/30s.wav".into())),
        })),
        items: vec![item("a", vec![span(1.0, 3.0), span(10.0, 12.0)])],
        priority: pb::Priority::Bulk.into(),
        ..Default::default()
    };
    let reply = c.embed(req).await.expect("embed").into_inner();
    assert_eq!(reply.vectors[0].windows_used, 2);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn bad_requests_are_refused_with_the_right_status() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    // More windows than the request bound (16 in the harness).
    let many = (0..17)
        .map(|i| span(f64::from(i), f64::from(i) + 0.5))
        .collect();
    let err = c
        .embed(request(samples(30.0), vec![item("x", many)]))
        .await
        .expect_err("too many");
    assert_eq!(err.code(), Code::InvalidArgument);
    // No class chosen.
    let mut unspecified = request(samples(2.0), vec![item("x", vec![span(0.0, 1.0)])]);
    unspecified.priority = pb::Priority::Unspecified.into();
    assert_eq!(
        c.embed(unspecified).await.expect_err("class").code(),
        Code::InvalidArgument
    );
    // A feature the engine does not serve.
    let mut feature = request(samples(2.0), vec![item("x", vec![span(0.0, 1.0)])]);
    feature.required_features = vec!["embed.future".into()];
    assert_eq!(
        c.embed(feature).await.expect_err("feature").code(),
        Code::FailedPrecondition
    );
    // Samples that are not whole floats; a backwards window; no audio.
    let torn = request(vec![0; 7], vec![item("x", vec![span(0.0, 1.0)])]);
    assert_eq!(
        c.embed(torn).await.expect_err("torn").code(),
        Code::InvalidArgument
    );
    let backwards = request(samples(4.0), vec![item("x", vec![span(3.0, 1.0)])]);
    assert_eq!(
        c.embed(backwards).await.expect_err("backwards").code(),
        Code::InvalidArgument
    );
    let none = pb::EmbedRequest {
        priority: pb::Priority::Bulk.into(),
        ..Default::default()
    };
    assert_eq!(
        c.embed(none).await.expect_err("none").code(),
        Code::InvalidArgument
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_source_without_an_ingest_is_a_failed_precondition() {
    let e = start(Options {
        ingest: false,
        ..Options::default()
    })
    .await;
    let mut c = client(&e).await;
    let req = pb::EmbedRequest {
        input: Some(pb::embed_request::Input::Source(pb::Source {
            location: Some(pb::source::Location::ScratchPath("/audio/5s.wav".into())),
        })),
        items: vec![item("a", vec![span(0.0, 1.0)])],
        priority: pb::Priority::Bulk.into(),
        ..Default::default()
    };
    assert_eq!(
        c.embed(req).await.expect_err("no ingest").code(),
        Code::FailedPrecondition
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn call_without_the_secret_is_refused() {
    let e = start(Options::default()).await;
    let mut bare = pb::embed_service_client::EmbedServiceClient::new(e.channel().await);
    let req = request(samples(2.0), vec![item("x", vec![span(0.0, 1.0)])]);
    assert_eq!(
        bare.embed(req.clone()).await.expect_err("no secret").code(),
        Code::Unauthenticated
    );
    assert!(client(&e).await.embed(req).await.is_ok());
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn requests_coalesce_into_units_on_the_runner() {
    let e = start(Options::default()).await;
    let mut tasks = Vec::new();
    for n in 0..6 {
        let mut c = client(&e).await;
        tasks.push(tokio::spawn(async move {
            let req = request(
                samples(4.0),
                vec![item(&format!("i{n}"), vec![span(0.0, 1.0), span(1.0, 2.0)])],
            );
            c.embed(req).await.expect("embed").into_inner()
        }));
    }
    for t in tasks {
        assert_eq!(t.await.expect("task").vectors[0].windows_used, 2);
    }
    let windows: usize = e.log.embeds().iter().sum();
    assert_eq!(windows, 12, "every window ran exactly once");
    assert!(
        e.log.embeds().iter().all(|n| *n <= 32),
        "units stay within the unit bound"
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn request_gender_classifies_each_item_from_its_windows_and_only_when_asked() {
    let model = Arc::new(CountingGender::default());
    let e = start(Options {
        gender: Some(model.clone()),
        ..Options::default()
    })
    .await;
    let mut c = client(&e).await;
    let items = || {
        vec![
            item("long", vec![span(0.0, 2.0)]),
            item("short", vec![span(0.0, 0.4)]),
            item("empty", vec![]),
        ]
    };
    let mut asked = request(samples(6.0), items());
    asked.request_gender = true;
    asked.required_features.push("embed.gender".into());
    let reply = c.embed(asked).await.expect("embed").into_inner();
    let g = reply.vectors[0].gender.as_ref().expect("a verdict");
    assert_eq!((g.label.as_str(), g.windows), ("male", 1));
    assert!(
        reply.vectors[1].gender.is_none(),
        "0.4 s is too short to vote"
    );
    assert!(reply.vectors[2].gender.is_none());
    assert_eq!(model.calls(), 1);

    let plain = c
        .embed(request(samples(6.0), items()))
        .await
        .expect("embed")
        .into_inner();
    assert!(plain.vectors.iter().all(|v| v.gender.is_none()));
    assert_eq!(model.calls(), 1, "not asked, not run");
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn without_a_gender_model_embed_refuses_the_feature_and_answers_without_genders() {
    let e = start(Options::default()).await;
    let mut c = client(&e).await;
    let mut listed = request(samples(3.0), vec![item("x", vec![span(0.0, 2.0)])]);
    listed.request_gender = true;
    listed.required_features.push("embed.gender".into());
    assert_eq!(
        c.embed(listed).await.expect_err("no model").code(),
        Code::FailedPrecondition
    );
    let mut unlisted = request(samples(3.0), vec![item("x", vec![span(0.0, 2.0)])]);
    unlisted.request_gender = true;
    let reply = c.embed(unlisted).await.expect("embed").into_inner();
    assert!(reply.vectors[0].gender.is_none());
    assert_eq!(reply.vectors[0].windows_used, 1);
    e.stop().await;
}
