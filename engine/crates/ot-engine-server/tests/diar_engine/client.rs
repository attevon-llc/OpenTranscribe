//! `ot-engine client` against an in-process engine: the binary is the one that ships.

#![expect(
    clippy::expect_used,
    reason = "helpers outside #[test] functions; a failed expect is a failed test"
)]

use std::path::Path;
use std::process::Command;

use serde_json::Value;

use crate::common::SECRET;
use crate::harness::{DiarEngine, Options, start};

/// Runs the binary with `args` plus the connection flags; returns stdout parsed as JSON.
async fn run(e: &DiarEngine, secret: &Path, args: Vec<String>) -> Value {
    let grpc = e.grpc.to_string();
    let secret = secret.to_owned();
    let out = tokio::task::spawn_blocking(move || {
        Command::new(env!("CARGO_BIN_EXE_ot-engine"))
            .arg("client")
            .args(args)
            .args(["--grpc", &grpc, "--secret-file"])
            .arg(secret)
            .output()
            .expect("run ot-engine")
    })
    .await
    .expect("join");
    assert!(
        out.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).expect("stdout is JSON")
}

fn secret_file(dir: &Path) -> std::path::PathBuf {
    let path = dir.join("secret");
    std::fs::write(&path, format!("{SECRET}\n")).expect("write secret");
    path
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn capacity_diarize_and_embed_round_trip() {
    let e = start(Options::default()).await;
    let dir = tempfile::tempdir().expect("tempdir");
    let secret = secret_file(dir.path());

    let cap = run(&e, &secret, vec!["capacity".into()]).await;
    assert!(
        cap["features"]
            .as_array()
            .expect("features")
            .contains(&"embed.windows".into())
    );

    let records = dir.path().join("records.json");
    let d = run(
        &e,
        &secret,
        vec![
            "diarize".into(),
            "/audio/20s.wav".into(),
            "--repeat".into(),
            "2".into(),
            "--out".into(),
            records.display().to_string(),
        ],
    )
    .await;
    assert_eq!(d["runs"].as_array().expect("runs").len(), 2);
    assert!((d["runs"][0]["audio_duration_s"].as_f64().expect("duration") - 20.0).abs() < 1e-6);
    assert!(d["runs"][0]["rtf"].as_f64().expect("rtf") > 0.0);
    let written: Value =
        serde_json::from_slice(&std::fs::read(&records).expect("records")).expect("json");
    assert_eq!(written.as_array().expect("records").len(), 2);

    let windows = dir.path().join("windows.json");
    std::fs::write(
        &windows,
        r#"[[0.0, 1.0], {"id": "named", "start_s": 2.0, "end_s": 3.0}]"#,
    )
    .expect("windows");
    let vectors = dir.path().join("vectors.json");
    let emb = run(
        &e,
        &secret,
        vec![
            "embed".into(),
            "--windows".into(),
            windows.display().to_string(),
            "--audio".into(),
            "/audio/10s.wav".into(),
            "--out".into(),
            vectors.display().to_string(),
        ],
    )
    .await;
    assert_eq!(
        (emb["windows"].as_u64(), emb["skipped"].as_u64()),
        (Some(2), Some(0))
    );
    let v: Value =
        serde_json::from_slice(&std::fs::read(&vectors).expect("vectors")).expect("json");
    assert_eq!(v["named"].as_array().expect("vector").len(), 256);
    assert!(v.get("w0").is_some());
    e.stop().await;
}
