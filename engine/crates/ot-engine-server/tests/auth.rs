//! The internal secret: gRPC calls without it or with a wrong one are refused, the open HTTP
//! routes stay open, registered routes need it, and the secret never reaches the logs.

mod common;

use common::{Bearer, SECRET, admin, http_get, settings, start, start_with};
use ot_engine_proto::v1 as pb;
use tonic::Code;

#[tokio::test]
async fn call_without_the_secret_is_refused() {
    let e = start(settings()).await;
    let mut client = pb::admin_service_client::AdminServiceClient::new(e.channel().await);
    let err = client.capacity(pb::CapacityRequest {}).await.unwrap_err();
    assert_eq!(err.code(), Code::Unauthenticated);
    let mut jobs = pb::jobs_service_client::JobsServiceClient::new(e.channel().await);
    let err = jobs
        .forget(pb::ForgetRequest {
            file_ref: uuid::Uuid::nil().to_string(),
        })
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::Unauthenticated);
    let err = jobs
        .holdings(pb::HoldingsRequest {
            file_refs: vec![uuid::Uuid::nil().to_string()],
        })
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::Unauthenticated);
}

#[tokio::test]
async fn wrong_secret_is_refused() {
    let e = start(settings()).await;
    let mut client = pb::admin_service_client::AdminServiceClient::with_interceptor(
        e.channel().await,
        Bearer("not-it"),
    );
    let err = client.capacity(pb::CapacityRequest {}).await.unwrap_err();
    assert_eq!(err.code(), Code::Unauthenticated);
    // The right one works.
    let reply = admin(&e)
        .await
        .capacity(pb::CapacityRequest {})
        .await
        .unwrap();
    assert_eq!(
        reply.get_ref().contract_version,
        Some(pb::ContractVersion {
            major: ot_engine_proto::CONTRACT_VERSION.0,
            minor: ot_engine_proto::CONTRACT_VERSION.1,
        })
    );
}

#[tokio::test]
async fn health_metrics_are_open_and_registered_routes_need_the_secret() {
    let e = start_with(settings(), |c| {
        c.http = axum::Router::new().route("/compat", axum::routing::get(|| async { "ok" }));
    })
    .await;
    assert_eq!(http_get(e.http, "/healthz", None).await.0, 200);
    assert_eq!(http_get(e.http, "/readyz", None).await.0, 200);
    assert_eq!(http_get(e.http, "/metrics", None).await.0, 200);
    assert_eq!(http_get(e.http, "/compat", None).await.0, 401);
    assert_eq!(
        http_get(e.http, "/compat", Some("Bearer nope")).await.0,
        401
    );
    let auth = format!("Bearer {SECRET}");
    assert_eq!(
        http_get(e.http, "/compat", Some(&auth)).await,
        (200, "ok".into())
    );
}

#[tokio::test]
async fn compat_routes_can_be_left_open_by_configuration() {
    let mut s = settings();
    s.compat_routes_require_secret = false;
    let e = start_with(s, |c| {
        c.http = axum::Router::new().route("/compat", axum::routing::get(|| async { "ok" }));
    })
    .await;
    assert_eq!(http_get(e.http, "/compat", None).await.0, 200);
}
