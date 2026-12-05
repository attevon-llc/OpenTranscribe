//! Spawning and ending the decoder child.
//!
//! The child's only channel is a socketpair end that becomes its stdin and stdout; everything else
//! is closed on exec, stderr is discarded and the environment is empty. The parent never sends
//! SIGKILL: it ends a child by closing the channel (the child sees EOF and exits), waits a grace,
//! sends SIGTERM if the child is still there, waits again and then leaves it to the kernel (the
//! CPU limit) and to `PR_SET_PDEATHSIG`. Signals go through [`Supervisor::terminate`], which has
//! no other signal to offer, and clippy forbids `Child::kill` and `kill_on_drop` in this
//! workspace.

use std::ffi::OsString;
use std::io;
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream as StdUnixStream;
use std::os::unix::process::ExitStatusExt as _;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::{OnceLock, mpsc};
use std::time::Duration;

use rustix::process::{Pid, Signal, kill_process};
use tokio::net::UnixStream;
use tokio::process::{Child, Command};

use crate::metrics::FailureReason;

/// The program and arguments of a decoder child.
#[derive(Debug, Clone)]
pub struct ChildCommand {
    /// Absolute path of the program.
    pub program: PathBuf,
    /// Its arguments.
    pub args: Vec<OsString>,
}

/// How a child ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExitKind {
    /// Exited with a status code.
    Code(i32),
    /// Died of a signal.
    Signal(i32),
}

impl ExitKind {
    /// The failure label for a child that ended without finishing its job.
    pub fn failure_reason(self) -> FailureReason {
        match self {
            Self::Signal(s) if s == Signal::SYS.as_raw() => FailureReason::Seccomp,
            // SIGXCPU at the soft limit. A SIGKILL is not claimed as a CPU limit: the soft limit
            // always comes first, and a bare SIGKILL is as likely the OOM killer.
            Self::Signal(s) if s == Signal::XCPU.as_raw() => FailureReason::CpuLimit,
            _ => FailureReason::Exit,
        }
    }
}

/// What reaping a child found.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ReapOutcome {
    /// How it ended; `None` when it was still running after SIGTERM and the grace.
    pub exit: Option<ExitKind>,
    /// Whether SIGTERM had to be sent.
    pub sent_term: bool,
}

/// Sends the one signal the parent ever sends, and hears how each child ended.
pub trait Supervisor: Send + Sync {
    /// SIGTERM to `pid`. There is deliberately no other method.
    fn terminate(&self, pid: u32);

    /// Called once per child after it was reaped or given up on.
    fn reaped(&self, _outcome: &ReapOutcome) {}
}

/// Signals through the kernel.
#[derive(Debug, Default, Clone, Copy)]
pub struct OsSupervisor;

impl Supervisor for OsSupervisor {
    fn terminate(&self, pid: u32) {
        if let Some(pid) = i32::try_from(pid).ok().and_then(Pid::from_raw) {
            // The child may have exited already; nothing to do about ESRCH.
            let _ = kill_process(pid, Signal::TERM);
        }
    }
}

/// A started child and the parent's end of its channel.
pub struct Spawned {
    /// The channel to the child.
    pub channel: UnixStream,
    /// The process.
    pub child: Child,
}

/// Starts `command` on the calling thread with a socketpair as stdin and stdout and
/// `--parent-pid <pid>` appended to its arguments. Engine code uses [`spawn_child`] instead.
///
/// # Errors
/// I/O errors from the socketpair or the spawn.
pub fn spawn(command: &ChildCommand) -> io::Result<Spawned> {
    let (parent_end, child_end) = StdUnixStream::pair()?;
    parent_end.set_nonblocking(true)?;
    let stdin = OwnedFd::from(child_end.try_clone()?);
    let stdout = OwnedFd::from(child_end);
    let child = Command::new(&command.program)
        .args(&command.args)
        // The child compares this with getppid() after PR_SET_PDEATHSIG (see `sandbox`).
        .arg("--parent-pid")
        .arg(std::process::id().to_string())
        .env_clear()
        .stdin(Stdio::from(stdin))
        .stdout(Stdio::from(stdout))
        .stderr(Stdio::null())
        .spawn()?;
    Ok(Spawned {
        channel: UnixStream::from_std(parent_end)?,
        child,
    })
}

/// Starts `command` from the dedicated spawner thread (see [`spawn`] for what the child gets).
///
/// # Errors
/// I/O errors from the socketpair or the spawn.
pub async fn spawn_child(command: &ChildCommand) -> io::Result<Spawned> {
    let (reply, answer) = tokio::sync::oneshot::channel();
    let request = SpawnRequest {
        command: command.clone(),
        runtime: tokio::runtime::Handle::current(),
        reply,
    };
    spawner()
        .try_send(request)
        .map_err(|e| io::Error::new(io::ErrorKind::WouldBlock, format!("child spawner: {e}")))?;
    answer
        .await
        .map_err(|_| io::Error::other("the child spawner thread is gone"))?
}

/// Children queued for the spawner thread at most.
const SPAWN_QUEUE: usize = 16;

struct SpawnRequest {
    command: ChildCommand,
    runtime: tokio::runtime::Handle,
    reply: tokio::sync::oneshot::Sender<io::Result<Spawned>>,
}

/// The one thread every child is spawned from. `PR_SET_PDEATHSIG` fires when the thread that
/// created the child exits, and a runtime worker thread can exit while the process lives, so no
/// child is created on one: this thread starts with the first spawn and lives until the process
/// ends.
fn spawner() -> &'static mpsc::SyncSender<SpawnRequest> {
    static SPAWNER: OnceLock<mpsc::SyncSender<SpawnRequest>> = OnceLock::new();
    SPAWNER.get_or_init(|| {
        let (tx, rx) = mpsc::sync_channel::<SpawnRequest>(SPAWN_QUEUE);
        // If the thread cannot start, `rx` is dropped and every send reports a closed channel.
        let _ = std::thread::Builder::new()
            .name("ot-child-spawner".into())
            .spawn(move || {
                for request in rx {
                    // tokio registers the child with the runtime that asked for it.
                    let _runtime = request.runtime.enter();
                    let _ = request.reply.send(spawn(&request.command));
                }
            });
        tx
    })
}

/// Waits for `child` to end after its channel was closed; SIGTERM after `grace`, then gives up
/// after another `grace` (the kernel's CPU limit still applies).
pub async fn reap(child: &mut Child, grace: Duration, supervisor: &dyn Supervisor) -> ReapOutcome {
    if let Ok(Ok(status)) = tokio::time::timeout(grace, child.wait()).await {
        return ReapOutcome {
            exit: Some(exit_kind(status)),
            sent_term: false,
        };
    }
    if let Some(pid) = child.id() {
        supervisor.terminate(pid);
    }
    let exit = match tokio::time::timeout(grace, child.wait()).await {
        Ok(Ok(status)) => Some(exit_kind(status)),
        _ => None,
    };
    ReapOutcome {
        exit,
        sent_term: true,
    }
}

fn exit_kind(status: std::process::ExitStatus) -> ExitKind {
    status.signal().map_or_else(
        || ExitKind::Code(status.code().unwrap_or(-1)),
        ExitKind::Signal,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exit_kinds_map_to_failure_reasons() {
        assert_eq!(
            ExitKind::Signal(31).failure_reason(),
            FailureReason::Seccomp
        );
        assert_eq!(
            ExitKind::Signal(24).failure_reason(),
            FailureReason::CpuLimit
        );
        assert_eq!(ExitKind::Signal(9).failure_reason(), FailureReason::Exit);
        assert_eq!(ExitKind::Signal(6).failure_reason(), FailureReason::Exit);
        assert_eq!(ExitKind::Signal(11).failure_reason(), FailureReason::Exit);
        assert_eq!(ExitKind::Code(1).failure_reason(), FailureReason::Exit);
    }
}
