//! A guarded child must be gone shortly after its parent ends. The control case proves the
//! observation can fail: without the guard the same child outlives its parent.

use std::path::Path;
use std::process::Command;
use std::time::{Duration, Instant};

const PARENT: &str = env!("CARGO_BIN_EXE_orphan-parent");
const GRACE: Duration = Duration::from_secs(5);

fn start(mode: &str, seconds: &str) -> anyhow::Result<u32> {
    let out = Command::new(PARENT).args([mode, seconds]).output()?;
    anyhow::ensure!(out.status.success(), "the parent failed to start its child");
    Ok(String::from_utf8_lossy(&out.stdout).trim().parse()?)
}

/// Running, i.e. present and not a zombie awaiting a reaper.
fn running(pid: u32) -> bool {
    let stat = std::fs::read_to_string(Path::new("/proc").join(pid.to_string()).join("stat"));
    stat.is_ok_and(|s| {
        s.rsplit(')')
            .next()
            .and_then(|t| t.split_whitespace().next())
            != Some("Z")
    })
}

fn gone_within(pid: u32, grace: Duration) -> bool {
    let deadline = Instant::now() + grace;
    while Instant::now() < deadline {
        if !running(pid) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    !running(pid)
}

#[test]
fn a_guarded_child_is_gone_within_the_grace_period_of_its_parent_ending() -> anyhow::Result<()> {
    let child = start("guarded", "120")?;
    assert!(gone_within(child, GRACE), "pid {child} outlived its parent");
    Ok(())
}

#[test]
fn control_an_unguarded_child_outlives_its_parent() -> anyhow::Result<()> {
    let child = start("unguarded", "8")?;
    assert!(
        !gone_within(child, Duration::from_secs(2)),
        "the observation cannot tell a dead child from a live one"
    );
    Ok(())
}
