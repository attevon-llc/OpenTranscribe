//! Children are spawned from one long-lived thread, so `PR_SET_PDEATHSIG` (which fires when the
//! spawning *thread* exits) cannot take a child down when a runtime worker thread ends.

use std::time::{Duration, Instant};

use ot_engine_audio::child::{ChildCommand, spawn_child};

const PROBE: &str = env!("CARGO_BIN_EXE_sandbox-probe");

#[test]
fn a_child_outlives_the_runtime_worker_that_asked_for_it() {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .unwrap();
    let command = ChildCommand {
        program: PROBE.into(),
        args: vec!["hold".into()],
    };
    // Ask from a worker thread, as the engine's async tasks do.
    let mut spawned = runtime
        .block_on(async {
            tokio::spawn(async move { spawn_child(&command).await })
                .await
                .unwrap()
        })
        .unwrap();
    drop(runtime); // the worker threads exit here
    std::thread::sleep(Duration::from_millis(400));
    assert!(
        spawned.child.try_wait().unwrap().is_none(),
        "the child must still be running"
    );

    drop(spawned.channel); // EOF on its stdin: it exits by itself
    let deadline = Instant::now() + Duration::from_secs(5);
    let status = loop {
        if let Some(status) = spawned.child.try_wait().unwrap() {
            break status;
        }
        assert!(Instant::now() < deadline, "the child did not leave on EOF");
        std::thread::sleep(Duration::from_millis(20));
    };
    assert!(status.success(), "{status:?}");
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

/// Incident 2026-12-05: decoder-like children outlived their parent for 16.5 hours. The parent
/// process (not just a thread) ends here; the child must follow within the grace period.
#[test]
fn a_child_is_gone_within_the_grace_period_of_its_parent_process_ending() {
    let out = std::process::Command::new(PROBE)
        .arg("spawn-and-exit")
        .output()
        .unwrap();
    assert!(out.status.success(), "{out:?}");
    let pid: u32 = String::from_utf8_lossy(&out.stdout).trim().parse().unwrap();
    let deadline = Instant::now() + Duration::from_secs(5);
    while running(pid) {
        assert!(
            Instant::now() < deadline,
            "child {pid} outlived its parent process"
        );
        std::thread::sleep(Duration::from_millis(50));
    }
}
