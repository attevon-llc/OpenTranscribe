//! `/healthz` says whether the values of the applied classes were measured.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use common::{SECRET, http_get};
use ot_engine_config::{LoadInputs, MapEnv, load};
use ot_engine_server::routes;
use ot_engine_server::secret::Secret;
use ot_engine_server::serve;
use ot_engine_server::settings::Settings;
use tokio::sync::oneshot;

async fn health_with(classes: &str) -> serde_json::Value {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([
            ("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g"),
            ("OT_ENGINE__GPU__CLASSES", classes),
        ]),
        gpu: None,
    })
    .unwrap();
    let mut s = Settings::from_loaded(&loaded).unwrap();
    s.http_bind = "127.0.0.1:0".parse().unwrap();
    s.grpc_bind = "127.0.0.1:0".parse().unwrap();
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
async fn healthz_reports_a_light_class_as_provisional_with_its_keys() {
    let health = health_with(r#"["light-small"]"#).await;
    let classes = &health["classes"];
    assert_eq!(
        classes["applied"],
        serde_json::json!(["light-small"]),
        "{health}"
    );
    assert_eq!(classes["values"], "provisional", "{health}");
    let keys = classes["provisional"].as_array().unwrap();
    assert_eq!(keys.len(), 7, "{health}");
    assert!(
        keys.iter()
            .any(|k| k == "models.whisper-large-v3-turbo.batching.max_batch"),
        "{health}"
    );
}

#[tokio::test]
async fn healthz_says_nothing_about_classes_when_none_is_applied() {
    let health = health_with("[]").await;
    assert!(health.get("classes").is_none(), "{health}");
}
