//! Live sessions in the served engine: `/v1/live` is mounted only when `[live]` configures a
//! slot, outside the internal secret, and `Admin.Capacity` reports the free slots.

mod common;

use common::{admin, http_get, settings, start};
use ot_engine_proto::v1 as pb;

/// An unknown path falls through to the secret-protected routes: 401 without the secret, 404
/// with it.
async fn assert_not_mounted(e: &common::Engine) {
    assert_eq!(http_get(e.http, "/v1/live", None).await.0, 401);
    let auth = format!("Bearer {}", common::SECRET);
    assert_eq!(http_get(e.http, "/v1/live", Some(&auth)).await.0, 404);
}

#[tokio::test]
async fn with_no_live_slot_there_is_no_route_and_no_capacity() {
    let e = start(settings()).await;
    assert_not_mounted(&e).await;
    let reply = admin(&e)
        .await
        .capacity(pb::CapacityRequest {})
        .await
        .unwrap();
    assert_eq!(reply.get_ref().live_slots_free, 0);
}

#[tokio::test]
async fn configured_slots_mount_the_route_and_show_in_capacity_and_metrics() {
    let keys = tempfile::tempdir().unwrap();
    let mut s = settings();
    s.config.live.max_redecode_sessions.parakeet = 3;
    s.config.live.max_redecode_sessions.whisper = 1;
    s.config.live.keys_dir = keys.path().to_string_lossy().into_owned();
    let e = start(s).await;
    // Mounted, and not behind the internal secret: a plain GET is refused by the WebSocket
    // upgrade itself, not with 404 or 401.
    let (status, _) = http_get(e.http, "/v1/live", None).await;
    assert!(![401, 404].contains(&status), "{status}");
    let reply = admin(&e)
        .await
        .capacity(pb::CapacityRequest {})
        .await
        .unwrap();
    assert_eq!(reply.get_ref().live_slots_free, 4);
    // A slot of one kind never serves another: the per-kind counts are what admission reads.
    let by_kind = &reply.get_ref().live_slots_free_by_kind;
    assert_eq!(by_kind.get("parakeet"), Some(&3));
    assert_eq!(by_kind.get("whisper"), Some(&1));
    assert_eq!(by_kind.get("nvidia_streaming"), Some(&0));
    let (_, metrics) = http_get(e.http, "/metrics", None).await;
    assert!(
        metrics.contains(r#"ot_engine_live_slots{engine="parakeet",state="free"} 3"#),
        "{metrics}"
    );
    assert!(metrics.contains("ot_engine_live_session_start_seconds_bucket"));
}

#[tokio::test]
async fn an_unreadable_key_directory_leaves_live_off_and_the_engine_serving() {
    let mut s = settings();
    s.config.live.max_streams = 2;
    s.config.live.keys_dir = "/nonexistent/live-keys".to_owned();
    let e = start(s).await;
    assert_eq!(http_get(e.http, "/readyz", None).await.0, 200);
    assert_not_mounted(&e).await;
}
