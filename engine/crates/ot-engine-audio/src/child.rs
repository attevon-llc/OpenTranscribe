//! Spawning and ending a media child.
//!
//! A child is spawned from one long-lived thread ([`spawn_child`]), with its standard streams as
//! pipes, an empty environment, every inherited descriptor closed on exec, and the sandbox entered
//! between fork and exec (`crate::sandbox::Prepared::enter`). A pidfd is opened for it at once,
//! so a later signal can never reach a recycled pid.
//!
//! Ending a child ([`reap`]): close its input and wait a grace; SIGTERM and wait again; then
//! SIGKILL through the pidfd (the one SIGKILL the engine sends, approved by the owner for the media
//! child only: plan tracker, "SIGKILL exception for the sandboxed decoder child") and wait once
//! more. Signals go through a [`Supervisor`], and clippy forbids `Child::kill` and `kill_on_drop`
//! in this workspace, so no other path signals a child.

use std::ffi::OsString;
use std::io;
use std::os::fd::{AsFd as _, AsRawFd as _, BorrowedFd, OwnedFd, RawFd};
use std::os::unix::process::{CommandExt as _, ExitStatusExt as _};
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::{Arc, OnceLock, mpsc};
use std::time::Duration;

use rustix::fs::{Dir, Mode, OFlags};
use rustix::io::{Errno, FdFlags, fcntl_getfd, fcntl_setfd};
use rustix::process::{Pid, PidfdFlags, Signal, kill_process, pidfd_open, pidfd_send_signal};
use tokio::process::{Child, Command};

use crate::metrics::FailureReason;
use crate::sandbox::{Prepared, SandboxPolicy};

/// The program, arguments and sandbox of a media child.
#[derive(Debug, Clone)]
pub struct ChildCommand {
    /// Absolute path of the program.
    pub program: PathBuf,
    /// Its arguments.
    pub args: Vec<OsString>,
    /// Its whole environment (it inherits none).
    pub env: Vec<(OsString, OsString)>,
    /// What it runs under. There is no unsandboxed spawn.
    pub sandbox: SandboxPolicy,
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
    pub(crate) fn failure_reason(self) -> FailureReason {
        match self {
            Self::Signal(s) if s == Signal::SYS.as_raw() => FailureReason::Seccomp,
            // SIGXCPU at the soft limit. A bare SIGKILL is not claimed as a CPU limit: the soft
            // limit always comes first, and SIGKILL is as likely the OOM killer or our own.
            Self::Signal(s) if s == Signal::XCPU.as_raw() => FailureReason::CpuLimit,
            _ => FailureReason::Exit,
        }
    }
}

/// What reaping a child found.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ReapOutcome {
    /// How it ended; `None` when it was still running after SIGKILL and the last grace.
    pub exit: Option<ExitKind>,
    /// Whether SIGTERM had to be sent.
    pub sent_term: bool,
    /// Whether SIGKILL had to be sent.
    pub sent_kill: bool,
}

/// Sends the two signals the parent may send a media child, and hears how each child ended.
pub trait Supervisor: Send + Sync {
    /// SIGTERM to `pid`.
    fn terminate(&self, pid: u32);

    /// SIGKILL through the child's pidfd, after SIGTERM and a grace went unanswered.
    fn kill(&self, pidfd: BorrowedFd<'_>);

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

    fn kill(&self, pidfd: BorrowedFd<'_>) {
        // A pidfd names this child even after its pid is reused; ESRCH means it is gone.
        let _ = pidfd_send_signal(pidfd, Signal::KILL);
    }
}

/// A started child and its pidfd.
#[derive(Debug)]
pub struct Spawned {
    /// The process, with piped stdin, stdout and stderr.
    pub child: Child,
    /// Its pidfd; `None` only on a kernel without `pidfd_open` (before 5.3), where SIGKILL is
    /// not sent and the CPU limit ends a child that ignores SIGTERM.
    pub pidfd: Option<OwnedFd>,
}

/// Starts `command` on the calling thread. Engine code uses [`spawn_child`] instead.
///
/// # Errors
/// I/O errors preparing the sandbox, entering it (the spawn fails, nothing runs) or spawning.
#[expect(
    unsafe_code,
    reason = "pre_exec is unsafe; the closure only makes system calls (Prepared::enter)"
)]
pub(crate) fn spawn(command: &ChildCommand) -> io::Result<Spawned> {
    close_inherited_on_exec()?;
    let prepared =
        Arc::new(Prepared::new(&command.sandbox).map_err(|e| io::Error::other(e.to_string()))?);
    let mut cmd = Command::new(&command.program);
    cmd.args(&command.args)
        .env_clear()
        .envs(command.env.iter().map(|(k, v)| (k, v)))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let in_child = Arc::clone(&prepared);
    // SAFETY: `enter` allocates nothing and takes no lock; it only sets limits, prctl flags and
    // installs the prepared Landlock ruleset and BPF programs, all async-signal-safe syscalls.
    unsafe {
        cmd.as_std_mut().pre_exec(move || in_child.enter());
    }
    let child = cmd.spawn()?;
    drop(cmd);
    drop(prepared);
    let pidfd = child
        .id()
        .and_then(|pid| i32::try_from(pid).ok())
        .and_then(Pid::from_raw)
        .and_then(|pid| pidfd_open(pid, PidfdFlags::empty()).ok());
    Ok(Spawned { child, pidfd })
}

/// Marks every descriptor above stderr close-on-exec, so a child gets only its three pipes.
///
/// What this process opens itself is already close-on-exec (std and tokio open with
/// `O_CLOEXEC`); what is not was inherited from whatever started the process: a `flock` wrapper's
/// lock file, a supervisor's pipe. Run before each spawn rather than once, so a descriptor a
/// library opened without the flag since is caught too.
///
/// # Errors
/// I/O errors listing `/proc/self/fd` or changing a descriptor's flags.
#[expect(
    unsafe_code,
    reason = "a descriptor known only by its number in /proc/self/fd is borrowed to set its flag"
)]
pub(crate) fn close_inherited_on_exec() -> io::Result<()> {
    let dir = rustix::fs::openat(
        rustix::fs::CWD,
        "/proc/self/fd",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    let listing_fd = dir.as_raw_fd();
    let mut stray: Vec<RawFd> = Vec::new();
    for entry in Dir::new(dir)? {
        let entry = entry?;
        let Ok(fd) = entry.file_name().to_string_lossy().parse::<RawFd>() else {
            continue; // `.` and `..`
        };
        if fd > 2 && fd != listing_fd {
            stray.push(fd);
        }
    }
    for fd in stray {
        // SAFETY: `fd` was open in this process a moment ago and the borrow lives only for the
        // two `fcntl` calls below, which neither read, write nor close it. If another thread
        // closed it meanwhile the call fails with EBADF (skipped); if the number was reused, the
        // new descriptor gets close-on-exec, which every descriptor this process opens has anyway.
        let fd = unsafe { BorrowedFd::borrow_raw(fd) };
        match fcntl_getfd(fd) {
            Ok(flags) if !flags.contains(FdFlags::CLOEXEC) => {
                match fcntl_setfd(fd, flags | FdFlags::CLOEXEC) {
                    Ok(()) | Err(Errno::BADF) => {}
                    Err(e) => return Err(e.into()),
                }
            }
            Ok(_) | Err(Errno::BADF) => {}
            Err(e) => return Err(e.into()),
        }
    }
    Ok(())
}

/// Starts `command` from the dedicated spawner thread (see `spawn` for what the child gets).
///
/// # Errors
/// I/O errors from the sandbox or the spawn.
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

/// Ends a child whose input was closed: waits `grace`, then SIGTERM and `grace`, then SIGKILL
/// through the pidfd and `grace` once more.
pub async fn reap(
    spawned: &mut Spawned,
    grace: Duration,
    supervisor: &dyn Supervisor,
) -> ReapOutcome {
    let child = &mut spawned.child;
    let mut outcome = ReapOutcome {
        exit: None,
        sent_term: false,
        sent_kill: false,
    };
    if let Ok(Ok(status)) = tokio::time::timeout(grace, child.wait()).await {
        outcome.exit = Some(exit_kind(status));
        return outcome;
    }
    if let Some(pid) = child.id() {
        supervisor.terminate(pid);
        outcome.sent_term = true;
    }
    if let Ok(Ok(status)) = tokio::time::timeout(grace, child.wait()).await {
        outcome.exit = Some(exit_kind(status));
        return outcome;
    }
    if let Some(pidfd) = &spawned.pidfd {
        supervisor.kill(pidfd.as_fd());
        outcome.sent_kill = true;
    }
    outcome.exit = match tokio::time::timeout(grace, child.wait()).await {
        Ok(Ok(status)) => Some(exit_kind(status)),
        _ => None,
    };
    outcome
}

/// How a finished child ended.
pub(crate) fn exit_kind(status: std::process::ExitStatus) -> ExitKind {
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
        assert_eq!(ExitKind::Code(1).failure_reason(), FailureReason::Exit);
    }
}
