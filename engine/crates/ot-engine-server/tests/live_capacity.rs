//! `/healthz` says whether the live slot counts were measured on this card.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use common::{SECRET, http_get, settings};
use ot_engine_config::CapacitySource;
use ot_engine_server::routes;
use ot_engine_server::secret::Secret;
use ot_engine_server::serve;
use tokio::sync::oneshot;

async fn live_health(source: CapacitySource, slots: u32) -> serde_json::Value {
    let mut s = settings();
    s.config.live.capacity_source = source;
    s.config.live.max_redecode_sessions.parakeet = slots;
    let secret = Secret::from_bytes(SECRET.as_bytes()).unwrap();
    let bound = serve::bind(s, secret, routes::register).await.unwrap();
    let http = bound.http_addr().unwrap();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    let health = serde_json::from_str(&http_get(http, "/healthz", None).await.1).unwrap();
    let _ = stop.send(());
    done.await.unwrap();
    health
}

#[tokio::test]
async fn healthz_reports_a_provisional_capacity() {
    let health = live_health(CapacitySource::Provisional, 2).await;
    assert_eq!(health["live"]["capacity_source"], "provisional", "{health}");
}

#[tokio::test]
async fn healthz_reports_a_measured_capacity_and_says_nothing_without_live_slots() {
    let health = live_health(CapacitySource::Measured, 2).await;
    assert_eq!(health["live"]["capacity_source"], "measured", "{health}");
    let none = live_health(CapacitySource::Provisional, 0).await;
    assert!(none.get("live").is_none(), "{none}");
}
