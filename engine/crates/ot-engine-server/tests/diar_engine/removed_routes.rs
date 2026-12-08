//! The v0.7.0 sidecar-compatible HTTP routes are gone: the backend talks gRPC to the engine.

use crate::harness::{Options, post, start};

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_sidecar_compatible_routes_do_not_exist() {
    let e = start(Options::default()).await;
    for path in ["/diarize", "/embed_window"] {
        let r = post(e.http, path, r#"{"wav_path":"/audio/10s.wav"}"#, true, &[]).await;
        assert_eq!(r.status, 404, "{path}: {}", r.body);
    }
    e.stop().await;
}
