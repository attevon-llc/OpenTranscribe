//! `secret_never_appears_in_logs`: every log line of every crate, at TRACE, while calls with
//! the right and a wrong secret succeed and fail, is captured by a `tracing` subscriber and
//! searched for the secret.
//!
//! Its own test binary: tracing caches per-callsite interest process-wide, so a scoped
//! subscriber in one test misses events while other tests run without one in parallel.

mod common;

use std::io::Write;
use std::sync::{Arc, Mutex};

use common::{Bearer, SECRET, admin, http_get, settings, start};
use ot_engine_proto::v1 as pb;

#[derive(Clone, Default)]
struct Captured(Arc<Mutex<Vec<u8>>>);

impl Write for Captured {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.0
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .extend_from_slice(buf);
        Ok(buf.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

#[tokio::test(flavor = "current_thread")]
async fn secret_never_appears_in_logs() {
    let captured = Captured::default();
    let sink = captured.clone();
    let subscriber = tracing_subscriber::fmt()
        .with_max_level(tracing::Level::TRACE)
        .with_writer(move || sink.clone())
        .finish();
    let _guard = tracing::subscriber::set_default(subscriber);
    let e = start(settings()).await;
    let _ = admin(&e)
        .await
        .capacity(pb::CapacityRequest {})
        .await
        .unwrap();
    let mut wrong = pb::admin_service_client::AdminServiceClient::with_interceptor(
        e.channel().await,
        Bearer("guess-1234"),
    );
    let _ = wrong.capacity(pb::CapacityRequest {}).await.unwrap_err();
    let auth = format!("Bearer {SECRET}");
    let _ = http_get(e.http, "/healthz", Some(&auth)).await;
    let logs = String::from_utf8_lossy(&captured.0.lock().unwrap()).into_owned();
    assert!(logs.contains("refused a gRPC call"), "the capture works");
    assert!(!logs.contains(SECRET), "the secret was logged");
    assert!(
        !logs.contains("guess-1234"),
        "a presented wrong secret was logged"
    );
}
