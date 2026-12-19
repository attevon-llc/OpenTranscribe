//! The real registration (`routes::register`) serves but stays not ready until the models are
//! provisioned: `/readyz` is 503 and `/healthz` says which state and which command fixes it.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use common::{http_get, serving_registered, settings};
use ot_engine_server::models::manifest::Manifest;

async fn healthz_and_readyz(dir: &std::path::Path) -> (serde_json::Value, (u16, String)) {
    let mut s = settings();
    s.config.models.speakrs_community1.dir = dir.display().to_string();
    serving_registered(s, |http| async move {
        let health = serde_json::from_str(&http_get(http, "/healthz", None).await.1).unwrap();
        let ready = http_get(http, "/readyz", None).await;
        assert_eq!(
            http_get(http, "/startupz", None).await.0,
            200,
            "missing models finish startup: the startup probe must not restart the pod in a loop"
        );
        (health, ready)
    })
    .await
}

fn pinned_dir(root: &std::path::Path) -> std::path::PathBuf {
    let manifest = Manifest::embedded().unwrap();
    manifest.set("diar").unwrap().path_under(root)
}

#[tokio::test]
async fn an_unverified_models_directory_leaves_the_engine_serving_but_not_ready() {
    let root = tempfile::tempdir().unwrap();
    let (health, (code, body)) = healthz_and_readyz(&pinned_dir(root.path())).await;
    assert_eq!(health["models_state"], "unverified", "{health}");
    assert!(
        health["models_reason"]
            .as_str()
            .unwrap()
            .contains("ot-engine models verify"),
        "{health}"
    );
    assert_eq!(health["models_verified"], false);
    assert_eq!(code, 503, "{body}");
    assert!(body.contains("unverified"), "{body}");
}

#[tokio::test]
async fn a_directory_that_is_not_the_pinned_revision_reads_failed_and_names_what_is_pinned() {
    let root = tempfile::tempdir().unwrap();
    let wrong = root.path().join("speakrs").join("0".repeat(40));
    let (health, (code, body)) = healthz_and_readyz(&wrong).await;
    assert_eq!(health["models_state"], "failed", "{health}");
    let pinned = Manifest::embedded()
        .unwrap()
        .set("diar")
        .unwrap()
        .revision
        .clone();
    assert!(health["models_reason"].as_str().unwrap().contains(&pinned));
    assert_eq!(code, 503, "{body}");
}
