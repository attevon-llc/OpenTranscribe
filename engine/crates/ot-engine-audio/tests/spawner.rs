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
