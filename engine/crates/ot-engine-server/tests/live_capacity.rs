//! `/healthz` says whether the live slot counts were measured on this card.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use common::{http_get, serving_registered, settings};
use ot_engine_config::CapacitySource;

async fn live_health(source: CapacitySource, slots: u32) -> serde_json::Value {
    let mut s = settings();
    s.config.live.capacity_source = source;
    s.config.live.max_redecode_sessions.parakeet = slots;
    serving_registered(s, |http| async move {
        serde_json::from_str(&http_get(http, "/healthz", None).await.1).unwrap()
    })
    .await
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
