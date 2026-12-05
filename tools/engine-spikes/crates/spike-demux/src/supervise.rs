//! A spike must never leave a child behind: every decoder child it starts dies with its parent,
//! has a CPU budget, and is killed when its wall-clock budget runs out.
//!
//! Incident, 2026-12-05: two `ot-demux-child` processes spun at 96% CPU for 16.5 hours after the
//! harness that started them (and its worktree) was gone. Three layers, the same ones the
//! product's decoder child uses (`engine/crates/ot-engine-audio/src/sandbox.rs`,
//! `process_hardening`, and `child.rs`):
//!
//! 1. `PR_SET_PDEATHSIG = SIGKILL` right after fork, then a re-check that the parent is still
//!    the process that forked (a parent that died before the call has already re-parented the
//!    child, and the signal is never sent). The product sets SIGTERM from inside the child after
//!    exec; here it is set between fork and exec so third-party children (ffmpeg) get it too.
//!    The signal fires when the parent *thread* that spawned the child exits, so spawn from a
//!    thread that outlives the child.
//! 2. `RLIMIT_CPU`: the kernel kills a child that burns more CPU than its budget.
//! 3. A wall-clock [`Watchdog`] that kills the child this process started, for a child that
//!    blocks instead of burning CPU. It is disarmed before the child is reaped, so it can never
//!    signal a recycled PID.
//!
//! Docs: prctl(2) `PR_SET_PDEATHSIG`, setrlimit(2), `std::os::unix::process::CommandExt::pre_exec`.
#![expect(
    unsafe_code,
    reason = "Command::pre_exec is the only way to run code between fork and exec"
)]

use std::io;
use std::os::unix::process::{CommandExt, parent_id};
use std::process::Command;
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::thread::JoinHandle;
use std::time::Duration;

use nix::sys::signal::{Signal, kill};
use nix::unistd::Pid;

/// CPU budget of one spike child, seconds. The longest ladder file decodes in a fraction of it.
pub const CHILD_CPU_SECONDS: u64 = 900;
/// Wall-clock budget of one spike child.
pub const CHILD_WALL_TIMEOUT: Duration = Duration::from_secs(1800);

/// Makes `command` die with this process and limits its CPU. Call before `spawn`.
pub fn guard(command: &mut Command, cpu_seconds: u64) {
    guard_expecting(command, cpu_seconds, std::process::id());
}

/// [`guard`] with the parent pid spelled out, so a test can pass a wrong one.
pub fn guard_expecting(command: &mut Command, cpu_seconds: u64, expected_parent: u32) {
    // SAFETY: the closure runs in the forked child before exec and only makes direct syscalls
    // (prctl, getppid, setrlimit); it allocates nothing and takes no locks.
    unsafe {
        command.pre_exec(move || {
            nix::sys::prctl::set_pdeathsig(Signal::SIGKILL).map_err(io::Error::from)?;
            // the signal covers deaths after the call above; a parent that died before it left us
            // re-parented, and nothing would ever signal us
            if parent_id() != expected_parent {
                return Err(io::Error::other("the parent process is gone"));
            }
            nix::sys::resource::setrlimit(
                nix::sys::resource::Resource::RLIMIT_CPU,
                cpu_seconds,
                cpu_seconds,
            )
            .map_err(io::Error::from)
        });
    }
}

/// Kills a child (SIGKILL: the harness ending the child it started) when the budget runs out.
#[derive(Debug)]
pub struct Watchdog {
    cancel: Option<Sender<()>>,
    thread: Option<JoinHandle<bool>>,
}

impl Watchdog {
    /// Starts counting. `pid` must be a child of this process that has not been reaped.
    #[must_use]
    pub fn arm(pid: u32, timeout: Duration) -> Self {
        let (cancel, rx) = mpsc::channel::<()>();
        let thread = std::thread::spawn(move || {
            if rx.recv_timeout(timeout) != Err(RecvTimeoutError::Timeout) {
                return false;
            }
            // an unreaped child's pid cannot be recycled, and `disarm` runs before the reap
            i32::try_from(pid).is_ok_and(|raw| kill(Pid::from_raw(raw), Signal::SIGKILL).is_ok())
        });
        Self {
            cancel: Some(cancel),
            thread: Some(thread),
        }
    }

    /// Stops the watchdog; call before reaping the child. True if it had already fired.
    pub fn disarm(&mut self) -> bool {
        drop(self.cancel.take());
        self.thread
            .take()
            .is_some_and(|t| t.join().unwrap_or(false))
    }
}

impl Drop for Watchdog {
    fn drop(&mut self) {
        self.disarm();
    }
}

#[cfg(test)]
mod tests {
    use std::process::Stdio;
    use std::time::Instant;

    use super::*;

    #[test]
    fn the_cpu_budget_is_applied() {
        let mut cmd = Command::new("sh");
        cmd.args(["-c", "ulimit -t"]);
        guard(&mut cmd, 7);
        let out = cmd.output().unwrap();
        assert_eq!(String::from_utf8_lossy(&out.stdout).trim(), "7");
    }

    #[test]
    fn a_child_whose_parent_is_not_the_expected_one_refuses_to_start() {
        let mut cmd = Command::new("true");
        guard_expecting(&mut cmd, 7, std::process::id() + 1);
        assert!(cmd.spawn().is_err());
    }

    #[test]
    fn the_watchdog_kills_a_child_that_overstays_and_not_one_that_finished() {
        let mut slow = Command::new("sleep")
            .arg("60")
            .stdout(Stdio::null())
            .spawn()
            .unwrap();
        let mut dog = Watchdog::arm(slow.id(), Duration::from_millis(200));
        let started = Instant::now();
        let status = slow.wait().unwrap();
        assert!(dog.disarm(), "the watchdog fired");
        assert!(!status.success() && started.elapsed() < Duration::from_secs(10));

        let mut quick = Command::new("true").spawn().unwrap();
        let mut dog = Watchdog::arm(quick.id(), Duration::from_secs(60));
        quick.wait().unwrap();
        assert!(!dog.disarm(), "disarmed before the budget ran out");
    }
}
