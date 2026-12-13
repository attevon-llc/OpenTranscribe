//! A decoder child that outlived its session keeps its slot; while any is left the engine is
//! degraded: `/readyz` is 503 and `/healthz` says so, and both recover when the child is gone.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use std::sync::{Arc, Mutex};
use std::time::Duration;

use common::{SECRET, http_get, settings};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_server::secret::Secret;
use ot_engine_server::serve;
use tokio::sync::oneshot;
use tonic::transport::Channel;
use tonic_health::pb::HealthCheckRequest;
use tonic_health::pb::health_check_response::ServingStatus;
use tonic_health::pb::health_client::HealthClient;

/// The overall health status once it reads `want_serving` (the mirror re-reads every second).
async fn grpc_serving(grpc: std::net::SocketAddr, want_serving: bool) -> ServingStatus {
    let channel = Channel::from_shared(format!("http://{grpc}"))
        .unwrap()
        .connect()
        .await
        .unwrap();
    let mut client = HealthClient::with_interceptor(channel, |mut request: tonic::Request<()>| {
        request
            .metadata_mut()
            .insert("authorization", format!("Bearer {SECRET}").parse().unwrap());
        Ok(request)
    });
    let mut status = ServingStatus::Unknown;
    for _ in 0..50 {
        let reply = client
            .check(HealthCheckRequest {
                service: String::new(),
            })
            .await
            .unwrap()
            .into_inner();
        status = ServingStatus::try_from(reply.status).unwrap();
        if (status == ServingStatus::Serving) == want_serving {
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    status
}

#[tokio::test]
async fn unreaped_decoder_children_make_the_engine_not_ready_until_they_are_gone() {
    let seen: Arc<Mutex<Option<Arc<EngineMetrics>>>> = Arc::default();
    let slot = Arc::clone(&seen);
    let secret = Secret::from_bytes(SECRET.as_bytes()).unwrap();
    let bound = serve::bind(settings(), secret, move |ctx, _| {
        *slot.lock().unwrap() = Some(Arc::clone(ctx.metrics));
        Ok(())
    })
    .await
    .unwrap();
    let http = bound.http_addr().unwrap();
    let grpc = bound.grpc_addr().unwrap();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    let metrics = seen.lock().unwrap().take().unwrap();
    for _ in 0..200 {
        if http_get(http, "/readyz", None).await.0 == 200 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    assert_eq!(http_get(http, "/readyz", None).await.0, 200);

    metrics.decode_unreaped_children.inc();
    let (code, body) = http_get(http, "/readyz", None).await;
    assert_eq!(code, 503, "{body}");
    assert!(body.contains("degraded"), "{body}");
    assert!(body.contains("decoder"), "{body}");
    let (code, health) = http_get(http, "/healthz", None).await;
    assert_eq!(code, 200, "/healthz stays 200 while the process serves");
    let json: serde_json::Value = serde_json::from_str(&health).unwrap();
    assert_eq!(json["status"], "degraded");
    assert_eq!(json["decode_unreaped_children"], 1);

    assert_eq!(grpc_serving(grpc, false).await, ServingStatus::NotServing);

    metrics.decode_unreaped_children.dec();
    assert_eq!(grpc_serving(grpc, true).await, ServingStatus::Serving);
    assert_eq!(http_get(http, "/readyz", None).await.0, 200);
    let json: serde_json::Value =
        serde_json::from_str(&http_get(http, "/healthz", None).await.1).unwrap();
    assert_eq!(json["status"], "ok");

    let _ = stop.send(());
    done.await.unwrap();
}

/// `/healthz` lists, for each model the card's ledger holds memory for, its precision, what it
/// leases and what was measured; without a card it lists none.
#[tokio::test]
async fn healthz_lists_the_ledgers_per_model_leases() {
    use ot_engine_core::metrics::LeaseRow;

    let seen: Arc<Mutex<Option<Arc<EngineMetrics>>>> = Arc::default();
    let slot = Arc::clone(&seen);
    let secret = Secret::from_bytes(SECRET.as_bytes()).unwrap();
    let bound = serve::bind(settings(), secret, move |ctx, _| {
        *slot.lock().unwrap() = Some(Arc::clone(ctx.metrics));
        Ok(())
    })
    .await
    .unwrap();
    let http = bound.http_addr().unwrap();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    let metrics = seen.lock().unwrap().take().unwrap();
    for _ in 0..200 {
        if http_get(http, "/readyz", None).await.0 == 200 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    let leases = |body: &str| -> serde_json::Value {
        serde_json::from_str::<serde_json::Value>(body).unwrap()["vram_leases"].clone()
    };
    assert_eq!(
        leases(&http_get(http, "/healthz", None).await.1),
        serde_json::json!([]),
        "no card, no leases"
    );

    metrics.set_lease_source(|| {
        vec![
            LeaseRow {
                model: "speakrs-community1".into(),
                precision: Some("segmentation fp32, embedding tf32".into()),
                leased_mib: 2731,
                measured_mib: Some(2482),
            },
            LeaseRow {
                model: "gender".into(),
                precision: Some("fp16".into()),
                leased_mib: 740,
                measured_mib: None,
            },
        ]
    });
    assert_eq!(
        leases(&http_get(http, "/healthz", None).await.1),
        serde_json::json!([
            {"model": "speakrs-community1", "precision": "segmentation fp32, embedding tf32",
             "leased_mib": 2731, "measured_mib": 2482},
            {"model": "gender", "precision": "fp16", "leased_mib": 740, "measured_mib": null},
        ])
    );

    let _ = stop.send(());
    done.await.unwrap();
}
