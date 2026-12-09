//! `/healthz` says whether the values of the profile and the applied classes were measured.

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
    health_of("rtx3080ti-12g", classes).await
}

async fn health_of(profile: &str, classes: &str) -> serde_json::Value {
    health_over(profile, classes, None).await
}

async fn health_over(
    profile: &str,
    classes: &str,
    operator_file: Option<&std::path::Path>,
) -> serde_json::Value {
    let loaded = load(&LoadInputs {
        operator_file,
        env: &MapEnv::new([
            ("OT_ENGINE__GPU__PROFILE", profile),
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

#[tokio::test]
async fn healthz_reports_a_derived_profile_as_provisional_and_the_measured_one_as_measured() {
    let health = health_of("a6000-48g", "[]").await;
    assert_eq!(health["profile"], "a6000-48g", "{health}");
    let values = &health["profile_values"];
    assert_eq!(values["values"], "provisional", "{health}");
    assert!(
        values["provisional"]
            .as_array()
            .unwrap()
            .iter()
            .any(|k| k == "gpu.vram_budget_mb"),
        "{health}"
    );
    let measured = health_with("[]").await;
    assert_eq!(
        measured["profile_values"]["values"], "measured",
        "{measured}"
    );
}

/// An operator file that sets derived keys of the profile: `/healthz` names the file for them
/// and keeps the profile's other derived keys provisional.
#[tokio::test]
async fn healthz_names_the_operator_file_for_the_derived_keys_it_sets() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("engine.toml");
    // Above the 13 123 MB the profile commits with Parakeet and Whisper pinned (GS-R R6).
    std::fs::write(&file, "[gpu]\nvram_budget_mb = 14000\n").unwrap();
    let health = health_over("a6000-48g", "[]", Some(&file)).await;
    let values = &health["profile_values"];
    assert_eq!(
        values["operator"]["gpu.vram_budget_mb"],
        format!("operator file {}", file.display()),
        "{health}"
    );
    let provisional = values["provisional"].as_array().unwrap();
    assert!(
        !provisional.iter().any(|k| k == "gpu.vram_budget_mb"),
        "{health}"
    );
    assert!(
        provisional.iter().any(|k| k == "decode.concurrency"),
        "{health}"
    );
    assert_eq!(values["values"], "provisional", "{health}");
}
