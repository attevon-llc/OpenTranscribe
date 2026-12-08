//! The load generator against in-process fakes: the fake batch engine over real gRPC and the
//! scripted live engine over a real WebSocket. No GPU, no stack.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use std::net::SocketAddr;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_bench::fake_batch::Fake;
use ot_engine_bench::fake_engine::{Script, serve};
use ot_engine_bench::load::grpc::GrpcTarget;
use ot_engine_bench::load::mix::LoadMix;
use ot_engine_bench::load::run::{LiveEndpoint, RunOptions, run};
use ot_engine_bench::sim::{Minter, Source};
use tokio::net::TcpListener;

const SECRET: &str = "s3cret";

async fn grpc(fake: &Fake) -> SocketAddr {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let incoming = tokio_stream_like(listener);
    let router = tonic::transport::Server::builder()
        .add_service(fake.admin())
        .add_service(fake.jobs());
    tokio::spawn(router.serve_with_incoming(incoming));
    addr
}

/// The listener as the stream `serve_with_incoming` takes.
fn tokio_stream_like(
    listener: TcpListener,
) -> impl futures_util::Stream<Item = std::io::Result<tokio::net::TcpStream>> {
    futures_util::stream::unfold(listener, |l| async move {
        let accepted = l.accept().await.map(|(s, _)| s);
        Some((accepted, l))
    })
}

fn mix(manifest: &Path, root: &Path, live_ws: bool) -> LoadMix {
    let corpus = serde_json::json!({"manifest": manifest, "root": root});
    let live = if live_ws {
        serde_json::json!([{"engine":"auto","sessions":2,"stagger_s":0.2,"corpus":corpus}])
    } else {
        serde_json::json!([])
    };
    let text = serde_json::json!({
        "schema":"ot-load-mix/v1","name":"e2e","seed":4,
        "batch":{"arrival":{"kind":"closed_loop","clients":2},"source":{"kind":"scratch_path"},
                 "class":"bulk","asr":{"family":"auto","language":"en"},"corpora":[corpus]},
        "live": live
    });
    LoadMix::from_json(&text.to_string()).unwrap()
}

fn script() -> Script {
    let lines: Vec<String> = (1..=2_u64)
        .map(|s| {
            format!(
                "{{\"at_audio_ms\":{},\"delay_ms\":30,\"event\":{{\"type\":\"partial\",\"utt\":1,\
                 \"rev\":{s},\"text\":\"w{s}\",\"words\":[]}}}}",
                s * 1000
            )
        })
        .collect();
    Script::parse(&lines.join("\n")).unwrap()
}

#[tokio::test]
async fn a_mix_plays_batch_and_live_together_and_the_report_has_both_sides() {
    let dir = tempfile::tempdir().unwrap();
    let (manifest, root) = common::corpus(dir.path(), 4, 3);
    let mix = mix(&manifest, &root, true);
    let fake = Fake::new(SECRET.into(), Duration::from_millis(100));
    let addr = grpc(&fake).await;
    let live = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let ws = format!("ws://{}/v1/live", live.local_addr().unwrap());
    tokio::spawn(serve(live, Arc::new(script())));
    let target = GrpcTarget::connect(&addr.to_string(), SECRET, mix.batch.as_ref().unwrap())
        .await
        .unwrap();
    let endpoint = LiveEndpoint {
        minter: Minter {
            source: Source::Local {
                key: Box::new(ed25519_dalek::SigningKey::from_bytes(&[7_u8; 32])),
                ws_url: ws,
                engine_name: "ot-engine".into(),
            },
            language: "en".into(),
            origin: None,
        },
    };
    let opts = RunOptions {
        window: Duration::from_secs(3),
        grace: Duration::from_secs(5),
        frame_ms: 40,
    };
    let report = run(&mix, dir.path(), Some(&target), Some(&endpoint), opts)
        .await
        .unwrap();

    let batch = report.batch.unwrap();
    // 100 ms jobs of 3 s of audio, two clients, 3 s window: about 60 jobs, 180 audio seconds.
    assert!(batch.completed >= 20, "{batch:?}");
    assert_eq!((batch.failed, batch.exhausted, batch.abandoned), (0, 0, 0));
    assert!(batch.audio_s_per_s > 20.0, "{}", batch.audio_s_per_s);
    assert!(batch.latency.unwrap().p50_ms >= 100.0);

    let live = report.live.unwrap();
    assert_eq!((live.sessions, live.failed_sessions.len()), (2, 0));
    let partial = &live.event_lag_ms["partial"];
    // The script sends each partial 30 ms after the audio it follows.
    assert!(partial.count >= 2, "{live:?}");
    assert!(
        (15.0..=200.0).contains(&partial.p50_ms),
        "{}",
        partial.p50_ms
    );
}

#[tokio::test]
async fn the_wrong_secret_is_refused_before_any_load_is_made() {
    let dir = tempfile::tempdir().unwrap();
    let (manifest, root) = common::corpus(dir.path(), 1, 1);
    let mix = mix(&manifest, &root, false);
    let fake = Fake::new(SECRET.into(), Duration::from_millis(1));
    let addr = grpc(&fake).await;
    let err = GrpcTarget::connect(&addr.to_string(), "wrong", mix.batch.as_ref().unwrap()).await;
    assert!(err.err().unwrap().contains("Admin.Capacity"));
}

#[tokio::test]
async fn refusals_for_capacity_and_unreadable_media_are_counted_not_credited() {
    let dir = tempfile::tempdir().unwrap();
    let (manifest, root) = common::corpus(dir.path(), 2, 1);
    let mix = mix(&manifest, &root, false);
    let fake = Fake::new(SECRET.into(), Duration::from_millis(10)).with_exhaust_every(2);
    let addr = grpc(&fake).await;
    let target = GrpcTarget::connect(&addr.to_string(), SECRET, mix.batch.as_ref().unwrap())
        .await
        .unwrap();
    let opts = RunOptions {
        window: Duration::from_secs(2),
        grace: Duration::from_secs(5),
        frame_ms: 40,
    };
    let report = run::<GrpcTarget>(&mix, dir.path(), Some(&target), None, opts)
        .await
        .unwrap();
    let batch = report.batch.unwrap();
    assert!(batch.exhausted >= 2 && batch.completed >= 2, "{batch:?}");
    assert!(report.live.is_none());

    // A corpus whose files are not there: the engine fails every job.
    std::fs::remove_dir_all(dir.path().join("audio")).unwrap();
    let report = run::<GrpcTarget>(&mix, dir.path(), Some(&target), None, opts)
        .await
        .unwrap();
    let batch = report.batch.unwrap();
    assert_eq!(batch.completed, 0);
    assert!(
        batch.failed > 0 && batch.failures[0].contains("audio/R"),
        "{batch:?}"
    );
}
