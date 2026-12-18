//! A job request that carries a W3C `traceparent` yields its stage spans under that trace, and
//! one without it does not join any. An in-memory exporter stands in for the collector; the
//! engine is the in-process one of `common` (the same gRPC service the binary serves).

#![expect(clippy::unwrap_used, reason = "a failed unwrap is a failed test")]

mod common;

use common::{events, jobs, new_id, request, settings, start};
use opentelemetry::trace::TracerProvider as _;
use opentelemetry_sdk::trace::{InMemorySpanExporter, SdkTracerProvider};
use tracing_subscriber::Layer;
use tracing_subscriber::filter::LevelFilter;
use tracing_subscriber::layer::SubscriberExt;

const TRACE_ID: &str = "4bf92f3577b34da6a3ce929d0e0e4736";
const CALLER_SPAN: &str = "00f067aa0ba902b7";

/// Runs one job, with `traceparent` when given, under an in-memory OpenTelemetry layer; returns
/// the spans it exported.
async fn run_job(traceparent: Option<String>) -> Vec<opentelemetry_sdk::trace::SpanData> {
    let exporter = InMemorySpanExporter::default();
    let provider = SdkTracerProvider::builder()
        .with_simple_exporter(exporter.clone())
        .build();
    let subscriber = tracing_subscriber::registry().with(
        tracing_opentelemetry::layer()
            .with_tracer(provider.tracer("test"))
            .with_filter(LevelFilter::INFO),
    );
    let _default = tracing::subscriber::set_default(subscriber);

    let e = start(settings()).await;
    let mut client = jobs(&e).await;
    let mut req = tonic::Request::new(request(&new_id(), "quick"));
    if let Some(tp) = traceparent {
        req.metadata_mut()
            .insert("traceparent", tp.parse().unwrap());
    }
    events(client.submit(req).await.unwrap().into_inner()).await;
    // The job span closes when the registry drops the job's context, just after the result.
    tokio::time::sleep(std::time::Duration::from_millis(200)).await;
    provider.force_flush().unwrap();
    exporter.get_finished_spans().unwrap()
}

#[tokio::test]
async fn stage_spans_join_the_callers_trace() {
    let spans = run_job(Some(format!("00-{TRACE_ID}-{CALLER_SPAN}-01"))).await;
    let job = spans.iter().find(|s| s.name == "job").expect("a job span");
    assert_eq!(job.span_context.trace_id().to_string(), TRACE_ID);
    assert_eq!(job.parent_span_id.to_string(), CALLER_SPAN);
    let stages: Vec<_> = spans.iter().filter(|s| s.name == "stage").collect();
    assert!(!stages.is_empty(), "no stage span: {spans:?}");
    for s in stages {
        assert_eq!(s.span_context.trace_id().to_string(), TRACE_ID);
        assert_eq!(s.parent_span_id, job.span_context.span_id());
    }
}

#[tokio::test]
async fn a_request_without_a_traceparent_starts_its_own_trace() {
    let spans = run_job(None).await;
    let job = spans.iter().find(|s| s.name == "job").expect("a job span");
    assert_ne!(job.span_context.trace_id().to_string(), TRACE_ID);
    assert!(spans.iter().any(|s| s.name == "stage"));
}

#[tokio::test]
async fn span_attributes_carry_no_content() {
    let spans = run_job(Some(format!("00-{TRACE_ID}-{CALLER_SPAN}-01"))).await;
    let keys: std::collections::BTreeSet<_> = spans
        .iter()
        .flat_map(|s| s.attributes.iter().map(|kv| kv.key.as_str().to_owned()))
        .collect();
    // Source location and thread are tracing-opentelemetry's own; the rest is ours.
    let allowed = ["job_id", "class", "stage", "target", "busy_ns", "idle_ns"];
    for k in &keys {
        assert!(
            allowed.contains(&k.as_str()) || k.starts_with("code.") || k.starts_with("thread."),
            "unexpected attribute {k}"
        );
    }
}
