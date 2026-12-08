//! Shutdown and faults through the real server: drain within `shutdown.drain_s`, UNAVAILABLE
//! for what does not finish and for new work, exit code 75 after a fault, health endpoints.

mod common;

use std::time::{Duration, Instant};

use common::{events, http_get, jobs, new_id, request, settings, start};
use ot_engine_proto::v1 as pb;
use ot_engine_server::healthcheck;
use ot_engine_server::serve::Exit;
use pb::job_event::Kind;
use tonic::Code;
use tonic_types::StatusExt;

fn error_of(kinds: &[Kind]) -> Option<pb::JobError> {
    match kinds.last() {
        Some(Kind::Error(e)) => Some(e.clone()),
        _ => None,
    }
}

#[tokio::test]
async fn shutdown_drains_within_drain_s() {
    let mut e = start(settings()).await; // drain_s = 2
    let mut client = jobs(&e).await;
    let short = client
        .submit(request(&new_id(), "sleep:500"))
        .await
        .unwrap()
        .into_inner();
    let long = client
        .submit(request(&new_id(), "sleep:30000"))
        .await
        .unwrap()
        .into_inner();
    tokio::time::sleep(Duration::from_millis(50)).await;
    let start = Instant::now();
    e.shutdown();
    tokio::time::sleep(Duration::from_millis(50)).await;
    let refused = client
        .submit(request(&new_id(), "quick"))
        .await
        .unwrap_err();
    assert_eq!(refused.code(), Code::Unavailable);
    assert_eq!(
        refused.get_details_error_info().unwrap().reason,
        "ERROR_REASON_DRAINING"
    );
    let (short, long) = tokio::join!(events(short), events(long));
    assert!(matches!(short.last(), Some(Kind::Result(_))), "{short:?}");
    let err = error_of(&long).unwrap();
    assert_eq!(err.code(), pb::ErrorCode::Unavailable);
    assert_eq!(err.reason(), pb::ErrorReason::Draining);
    assert!(err.retryable);
    let exit = e.done.await.unwrap();
    assert_eq!(exit, Exit::Clean);
    assert_eq!(exit.code(), 0);
    assert!(
        start.elapsed() < Duration::from_secs(3),
        "{:?}",
        start.elapsed()
    );
}

#[tokio::test]
async fn fault_latch_fails_inflight_and_exits_75() {
    let e = start(settings()).await;
    let mut client = jobs(&e).await;
    let running = client
        .submit(request(&new_id(), "gate"))
        .await
        .unwrap()
        .into_inner();
    tokio::time::sleep(Duration::from_millis(50)).await;
    e.readiness
        .fault_latch()
        .trip("cuda: an illegal memory access was encountered");
    let err = error_of(&events(running).await).unwrap();
    assert_eq!(err.code(), pb::ErrorCode::Unavailable);
    assert_eq!(err.reason(), pb::ErrorReason::GpuFault);
    let exit = e.done.await.unwrap();
    assert_eq!(exit, Exit::Faulted);
    assert_eq!(exit.code(), 75);
}

#[tokio::test]
async fn health_follows_readiness_and_the_healthcheck_command_reads_it() {
    let mut e = start(settings()).await;
    let (code, body) = http_get(e.http, "/healthz", None).await;
    assert_eq!(code, 200);
    let json: serde_json::Value = serde_json::from_str(&body).unwrap();
    assert_eq!(json["state"], "ready");
    let (major, minor) = ot_engine_proto::CONTRACT_VERSION;
    assert_eq!(json["contract_version"], format!("{major}.{minor}"));
    assert_eq!(
        healthcheck::get_status(e.http, "/readyz").await.unwrap(),
        hyper::StatusCode::OK
    );
    assert_eq!(http_get(e.http, "/startupz", None).await.0, 200);
    let (_, metrics) = http_get(e.http, "/metrics", None).await;
    assert!(metrics.contains("ot_engine_config_info{"));
    // A draining engine is alive but not ready.
    let _held = jobs(&e)
        .await
        .submit(request(&new_id(), "sleep:1000"))
        .await
        .unwrap();
    e.shutdown();
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert_eq!(http_get(e.http, "/healthz", None).await.0, 200);
    assert_eq!(http_get(e.http, "/readyz", None).await.0, 503);
    assert_eq!(
        http_get(e.http, "/startupz", None).await.0,
        200,
        "a draining engine has started: no restart"
    );
    e.done.await.unwrap();
    assert!(
        healthcheck::get_status(e.http, "/healthz").await.is_err(),
        "closed after exit"
    );
}
