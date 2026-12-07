//! Children are spawned from one long-lived thread, so `PR_SET_PDEATHSIG` (which fires when the
//! spawning *thread* exits) cannot take a child down when a runtime worker thread ends; and a
//! child that ignores SIGTERM is ended with SIGKILL through its pidfd.

mod common;

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::child::{ChildCommand, ExitKind, reap, spawn_child};
use ot_engine_audio::sandbox::SandboxPolicy;
use tokio::io::AsyncReadExt as _;

const PROBE: &str = env!("CARGO_BIN_EXE_sandbox-probe");

fn command(mode: &str) -> ChildCommand {
    ChildCommand {
        program: PROBE.into(),
        args: vec![mode.into()],
        env: Vec::new(),
        sandbox: SandboxPolicy {
            cpu_seconds: 30,
            address_space_mib: 4096,
            runtime_paths: [
                "/lib",
                "/lib64",
                "/usr/lib",
                "/usr/lib64",
                "/etc/ld.so.cache",
                PROBE,
            ]
            .iter()
            .map(PathBuf::from)
            .collect(),
            ..SandboxPolicy::default()
        },
    }
}

/// Running, i.e. present and not a zombie awaiting a reaper.
fn running(pid: u32) -> bool {
    std::fs::read_to_string(format!("/proc/{pid}/stat")).is_ok_and(|stat| {
        stat.rsplit(')')
            .next()
            .and_then(|tail| tail.split_whitespace().next())
            != Some("Z")
    })
}

#[test]
fn a_child_outlives_the_runtime_worker_that_asked_for_it() {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap();
    let (pid, stdin) = runtime.block_on(async {
        tokio::spawn(async {
            let mut spawned = spawn_child(&command("hold")).await.unwrap();
            let stdin = spawned.child.stdin.take().unwrap().into_owned_fd().unwrap();
            (spawned.child.id().unwrap(), stdin)
        })
        .await
        .unwrap()
    });
    drop(runtime); // the worker threads exit here
    std::thread::sleep(Duration::from_millis(400));
    assert!(running(pid), "the child must still be running");
    drop(stdin); // EOF: it exits by itself
    let deadline = std::time::Instant::now() + Duration::from_secs(5);
    while running(pid) {
        assert!(
            std::time::Instant::now() < deadline,
            "the child did not leave on EOF"
        );
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[tokio::test]
async fn a_child_that_ignores_sigterm_is_killed_through_its_pidfd() {
    let recorder = Arc::new(common::Recorder::default());
    let mut spawned = spawn_child(&command("ignore-term")).await.unwrap();
    let mut ready = [0u8; 1];
    spawned
        .child
        .stdout
        .as_mut()
        .unwrap()
        .read_exact(&mut ready)
        .await
        .unwrap();
    drop(spawned.child.stdin.take());
    let outcome = reap(&mut spawned, Duration::from_millis(300), &*recorder).await;
    assert!(outcome.sent_term && outcome.sent_kill, "{outcome:?}");
    assert_eq!(outcome.exit, Some(ExitKind::Signal(9)));
    assert_eq!(*recorder.killed.lock().unwrap(), 1);
}
