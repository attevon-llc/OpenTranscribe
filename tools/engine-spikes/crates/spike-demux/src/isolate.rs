//! Sandbox for the decoder child (S8): empty network namespace, CPU and address-space limits,
//! `no_new_privs` and a seccomp allow-list, applied between `fork` and `exec`.
//!
//! Everything is a safe wrapper (nix, seccompiler) except `Command::pre_exec` itself, whose
//! contract is that the closure is async-signal-safe: it only issues syscalls, and the seccomp
//! program is compiled in the parent before the fork.
//!
//! `unshare(CLONE_NEWUSER)` needs unprivileged user namespaces; Ubuntu 24.04 restricts them with
//! AppArmor (`kernel.apparmor_restrict_unprivileged_userns`). A refusal surfaces as the spawn
//! error and is recorded in the S8 result: that is itself a finding for the engine's deployment.
#![expect(
    unsafe_code,
    reason = "Command::pre_exec is the only way to sandbox between fork and exec"
)]

use std::collections::BTreeMap;
use std::io;
use std::os::unix::process::CommandExt;
use std::process::Command;

use clap::ValueEnum;
use seccompiler::{BpfProgram, SeccompAction, SeccompFilter, SeccompRule, TargetArch};

/// What the filter does with a syscall outside the allow-list.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum SeccompMode {
    /// No filter.
    Off,
    /// Deny with EPERM.
    Allowlist,
    /// Allow but log to the kernel audit log, to extend the list from a real decode.
    Log,
}

/// Resource limits of the child.
#[derive(Debug, Clone, Copy)]
pub struct Limits {
    /// `RLIMIT_CPU`, seconds.
    pub cpu_seconds: u64,
    /// `RLIMIT_AS`, bytes.
    pub address_space_bytes: u64,
    /// Enter empty user and network namespaces.
    pub no_network: bool,
}

/// Sandbox setup failure (before the fork).
#[derive(Debug, thiserror::Error)]
pub enum IsolateError {
    /// seccomp program could not be built.
    #[error("seccomp: {0}")]
    Seccomp(String),
    /// Not x86_64.
    #[error("the allow-list is written for x86_64 only")]
    UnsupportedArch,
}

/// Syscalls a libavformat/libavcodec decode of one audio stream to a pipe needs, plus the exec of
/// the program itself. No `socket`, `connect`, `bind` or `accept`: the child cannot open a new
/// connection (it reads and writes inherited descriptors only).
#[cfg(target_arch = "x86_64")]
fn allowed() -> Vec<i64> {
    use nix::libc::*;
    vec![
        SYS_read,
        SYS_write,
        SYS_open,
        SYS_openat,
        SYS_close,
        SYS_stat,
        SYS_fstat,
        SYS_lstat,
        SYS_newfstatat,
        SYS_statx,
        SYS_lseek,
        SYS_mmap,
        SYS_mprotect,
        SYS_munmap,
        SYS_brk,
        SYS_rt_sigaction,
        SYS_rt_sigprocmask,
        SYS_rt_sigreturn,
        SYS_sigaltstack,
        SYS_ioctl,
        SYS_pread64,
        SYS_pwrite64,
        SYS_readv,
        SYS_writev,
        SYS_access,
        SYS_faccessat,
        SYS_faccessat2,
        SYS_pipe,
        SYS_pipe2,
        SYS_dup,
        SYS_dup2,
        SYS_dup3,
        SYS_nanosleep,
        SYS_clock_nanosleep,
        SYS_clock_gettime,
        SYS_clock_getres,
        SYS_gettimeofday,
        SYS_getpid,
        SYS_gettid,
        SYS_getppid,
        SYS_getuid,
        SYS_geteuid,
        SYS_getgid,
        SYS_getegid,
        SYS_clone,
        SYS_clone3,
        SYS_execve,
        SYS_exit,
        SYS_exit_group,
        SYS_wait4,
        SYS_futex,
        SYS_set_tid_address,
        SYS_set_robust_list,
        SYS_get_robust_list,
        SYS_rseq,
        SYS_prlimit64,
        SYS_getrlimit,
        SYS_getrandom,
        SYS_madvise,
        SYS_mremap,
        SYS_sched_getaffinity,
        SYS_sched_yield,
        SYS_getcwd,
        SYS_readlink,
        SYS_readlinkat,
        SYS_fcntl,
        SYS_getdents64,
        SYS_arch_prctl,
        SYS_uname,
        SYS_sysinfo,
        SYS_membarrier,
        SYS_fadvise64,
        SYS_poll,
        SYS_ppoll,
        SYS_select,
        SYS_pselect6,
        SYS_epoll_create1,
        SYS_epoll_ctl,
        SYS_epoll_wait,
        SYS_epoll_pwait,
        SYS_eventfd2,
        SYS_prctl,
        SYS_tgkill,
        SYS_umask,
        SYS_flock,
        SYS_recvmsg,
        SYS_sendto,
        SYS_recvfrom,
        SYS_shutdown,
        SYS_sendmsg,
    ]
}

#[cfg(target_arch = "x86_64")]
fn program(mode: SeccompMode) -> Result<Option<BpfProgram>, IsolateError> {
    let mismatch = match mode {
        SeccompMode::Off => return Ok(None),
        SeccompMode::Allowlist => SeccompAction::Errno(nix::libc::EPERM as u32),
        SeccompMode::Log => SeccompAction::Log,
    };
    let rules: BTreeMap<i64, Vec<SeccompRule>> =
        allowed().into_iter().map(|n| (n, Vec::new())).collect();
    let filter = SeccompFilter::new(rules, mismatch, SeccompAction::Allow, TargetArch::x86_64)
        .map_err(|e| IsolateError::Seccomp(e.to_string()))?;
    let program: BpfProgram = filter
        .try_into()
        .map_err(|e: seccompiler::BackendError| IsolateError::Seccomp(e.to_string()))?;
    Ok(Some(program))
}

#[cfg(not(target_arch = "x86_64"))]
fn program(_: SeccompMode) -> Result<Option<BpfProgram>, IsolateError> {
    Err(IsolateError::UnsupportedArch)
}

/// Arranges for `command` to run sandboxed. Call before `spawn`.
///
/// # Errors
/// [`IsolateError`] when the filter cannot be built; namespace and rlimit failures surface later
/// as the spawn error.
pub fn isolate(
    command: &mut Command,
    limits: Limits,
    mode: SeccompMode,
) -> Result<(), IsolateError> {
    let bpf = program(mode)?;
    // SAFETY: the closure runs in the forked child before exec and only makes direct syscalls
    // (unshare, setrlimit, prctl, seccomp); it allocates nothing and takes no locks. The
    // seccomp program was compiled in the parent.
    unsafe {
        command.pre_exec(move || {
            if limits.no_network {
                nix::sched::unshare(
                    nix::sched::CloneFlags::CLONE_NEWUSER | nix::sched::CloneFlags::CLONE_NEWNET,
                )
                .map_err(io::Error::from)?;
            }
            nix::sys::resource::setrlimit(
                nix::sys::resource::Resource::RLIMIT_CPU,
                limits.cpu_seconds,
                limits.cpu_seconds,
            )
            .map_err(io::Error::from)?;
            nix::sys::resource::setrlimit(
                nix::sys::resource::Resource::RLIMIT_AS,
                limits.address_space_bytes,
                limits.address_space_bytes,
            )
            .map_err(io::Error::from)?;
            nix::sys::prctl::set_no_new_privs().map_err(io::Error::from)?;
            if let Some(program) = &bpf {
                seccompiler::apply_filter(program).map_err(|e| io::Error::other(e.to_string()))?;
            }
            Ok(())
        });
    }
    Ok(())
}

#[cfg(all(test, target_arch = "x86_64"))]
mod tests {
    use super::*;

    #[test]
    fn the_allow_list_has_no_network_syscalls_and_compiles() {
        let list = allowed();
        for banned in [
            nix::libc::SYS_socket,
            nix::libc::SYS_connect,
            nix::libc::SYS_bind,
            nix::libc::SYS_accept,
        ] {
            assert!(
                !list.contains(&banned),
                "syscall {banned} must not be allowed"
            );
        }
        assert!(list.contains(&nix::libc::SYS_execve) && list.contains(&nix::libc::SYS_read));
        assert!(program(SeccompMode::Allowlist).unwrap().is_some());
        assert!(program(SeccompMode::Log).unwrap().is_some());
        assert!(program(SeccompMode::Off).unwrap().is_none());
    }

    #[test]
    fn a_limited_child_runs_and_a_cpu_limit_is_applied() {
        // no user namespace here: this test must pass on hosts that restrict them
        let limits = Limits {
            cpu_seconds: 5,
            address_space_bytes: 1 << 32,
            no_network: false,
        };
        let mut cmd = Command::new("sh");
        cmd.args(["-c", "ulimit -t"]);
        isolate(&mut cmd, limits, SeccompMode::Off).unwrap();
        let out = cmd.output().unwrap();
        assert_eq!(String::from_utf8_lossy(&out.stdout).trim(), "5");
    }
}
