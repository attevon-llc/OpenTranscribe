//! `server.roles` picks the parts a process serves: the single-host engine serves all of them; a
//! cloud deployment runs one part per service and scales each on its own. A part that is not
//! served loads nothing and cannot hold the engine out of readiness.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use common::{SECRET, http_get, settings};
use ot_engine_config::EngineRole;
use ot_engine_server::routes;
use ot_engine_server::secret::Secret;
use ot_engine_server::serve;
use tokio::sync::oneshot;

/// `/healthz` and `/readyz` of the real registration serving `roles`, with no model provisioned
/// (the models root is an empty directory) and no `Text` capability.
async fn serving(roles: &[EngineRole]) -> (serde_json::Value, u16) {
    let root = tempfile::tempdir().unwrap();
    let mut s = settings();
    s.config.server.roles = roles.to_vec();
    s.config.text.roles = Vec::new();
    s.config.models.speakrs_community1.dir = root.path().join("speakrs").display().to_string();
    let secret = Secret::from_bytes(SECRET.as_bytes()).unwrap();
    let bound = serve::bind(s, secret, routes::register).await.unwrap();
    let http = bound.http_addr().unwrap();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    let health = serde_json::from_str(&http_get(http, "/healthz", None).await.1).unwrap();
    let ready = http_get(http, "/readyz", None).await.0;
    let _ = stop.send(());
    done.await.unwrap();
    (health, ready)
}

#[tokio::test]
async fn a_text_only_service_loads_no_audio_model_and_is_ready() {
    let (health, ready) = serving(&[EngineRole::Text]).await;
    assert_eq!(ready, 200, "{health}");
    assert!(health.get("models_state").is_none(), "{health}");
    assert!(health.get("asr_state").is_none(), "{health}");
}

#[tokio::test]
async fn a_diarization_service_does_not_try_speech_recognition() {
    let (health, ready) = serving(&[EngineRole::Diarization]).await;
    assert_eq!(ready, 503, "the diarization models are not provisioned");
    assert_eq!(health["models_state"], "failed", "{health}");
    assert!(health.get("asr_state").is_none(), "{health}");
}

#[tokio::test]
async fn an_asr_service_does_not_wait_for_the_diarization_models() {
    let (health, _) = serving(&[EngineRole::Asr]).await;
    assert!(health.get("models_state").is_none(), "{health}");
    assert_eq!(health["asr_state"], "unavailable", "{health}");
}

#[tokio::test]
async fn the_default_serves_every_part() {
    let (health, ready) = serving(&[EngineRole::All]).await;
    assert_eq!(ready, 503);
    assert_eq!(health["models_state"], "failed", "{health}");
    assert_eq!(health["asr_state"], "unavailable", "{health}");
}
