//! `ot-engine serve | healthcheck | selftest` through the built binary (the image's `CMD` and
//! `HEALTHCHECK` call these).

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use std::process::{Command, Output};

use common::{settings, start};

fn engine(args: &[&str], env: &[(&str, &str)]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_ot-engine"))
        .args(args)
        .env_clear()
        .envs(env.iter().copied())
        .output()
        .unwrap()
}

#[tokio::test]
async fn healthcheck_exits_0_against_a_serving_engine_and_1_against_nothing() {
    let e = start(settings()).await;
    let addr = e.http.to_string();
    let ok = tokio::task::spawn_blocking(move || engine(&["healthcheck", "--addr", &addr], &[]))
        .await
        .unwrap();
    assert_eq!(
        ok.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&ok.stderr)
    );
    let addr = e.http.to_string();
    let ready = tokio::task::spawn_blocking(move || {
        engine(&["healthcheck", "--ready", "--addr", &addr], &[])
    })
    .await
    .unwrap();
    assert_eq!(ready.status.code(), Some(0));
    // A port nothing listens on.
    let free = std::net::TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap();
    let down = tokio::task::spawn_blocking(move || {
        engine(&["healthcheck", "--addr", &free.to_string()], &[])
    })
    .await
    .unwrap();
    assert_eq!(down.status.code(), Some(1));
}

#[test]
fn serve_refuses_a_configuration_with_pending_values() {
    // Every shipped profile resolves every row, so an operator file leaves one pending. The
    // profile is named, so the result does not depend on which card `auto` finds on the test host.
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("pending.toml");
    std::fs::write(&file, "[decode]\nconcurrency = { pending = \"S8\" }\n").unwrap();
    let out = engine(
        &["serve", "--operator-file", file.to_str().unwrap()],
        &[("OT_ENGINE__GPU__PROFILE", "cpu")],
    );
    assert_eq!(out.status.code(), Some(2));
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(stderr.contains("pending S8"), "{stderr}");
    assert!(stderr.contains("decode.concurrency"), "{stderr}");
}

#[test]
fn selftest_lists_its_cases() {
    let out = engine(&["selftest", "--list"], &[]);
    assert_eq!(out.status.code(), Some(0));
    let text = String::from_utf8_lossy(&out.stdout);
    for name in ["config-resolved", "secret-file", "metrics-render"] {
        assert!(text.contains(name));
    }
    let one = engine(&["selftest", "metrics-render"], &[]);
    assert_eq!(one.status.code(), Some(0));
    assert_eq!(
        String::from_utf8_lossy(&one.stdout).trim(),
        "ok   metrics-render"
    );
}
