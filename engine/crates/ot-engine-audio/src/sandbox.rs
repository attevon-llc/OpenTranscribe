//! What a decoder child does to itself before it reads one byte of media.
//!
//! The steps run in this order and each is fatal if it fails ([`apply`]):
//!
//! 1. `PR_SET_NO_NEW_PRIVS`, `PR_SET_DUMPABLE = 0`, `PR_SET_PDEATHSIG = SIGTERM`;
//! 2. resource limits: `RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_NOFILE`, `RLIMIT_CORE = 0`,
//!    `RLIMIT_FSIZE = 0`;
//! 3. a check that no descriptor but stdin, stdout and stderr is open. This is a refusal, not a
//!    close: the parent spawns the child with close-on-exec everywhere, so a stray descriptor
//!    means a bug upstream, and closing it would hide that. The design text of the plan says
//!    "close every descriptor"; refusing is the deliberate departure, and a listing that cannot
//!    be read or parsed refuses too;
//! 4. Landlock: no filesystem access at all, or read-only access to the files in the policy;
//! 5. seccomp: an allow-list with kill-process as the default action.
//!
//! A separate UID is not used: the engine container runs non-root with every capability dropped
//! and `no-new-privs`, so a same-UID child can neither change identity nor create a user
//! namespace. The allow-list removes what a same-UID process could do to its parent: no
//! `socket`/`connect`/`bind`, no `open*`, no `execve`, no `kill`/`ptrace`/`process_vm_*`, and
//! `tgkill` only for SIGABRT on the child's own pid (what `abort()` does),
//! no `prctl` after setup, no namespace calls (`unshare`, `setns`), and `clone` only as a thread
//! (no `fork`, no `CLONE_PARENT`, no `CLONE_NEW*`).
//!
//! `PR_SET_PDEATHSIG` fires when the parent *thread* that spawned the child exits, so the engine
//! spawns children from a runtime worker thread, which lives as long as the runtime.
//!
//! The allow-list below is the initial set for one audio stream decoded to a pipe with
//! libavformat and libavcodec on one thread; the S8 harness is the reference for what libav
//! needs, and every addition states its reason in the table.
//!
//! Docs: seccomp(2), prctl(2), setrlimit(2), landlock(7), `seccompiler` 0.5.0 and `landlock`
//! 0.4.8 on docs.rs.

use std::collections::BTreeMap;
use std::os::fd::AsRawFd as _;
use std::path::PathBuf;

use landlock::{
    ABI, Access, AccessFs, CompatLevel, Compatible, PathBeneath, PathFd, Ruleset, RulesetAttr,
    RulesetCreatedAttr, RulesetStatus,
};
use rustix::fs::{Dir, Mode, OFlags};
use rustix::process::{DumpableBehavior, Resource, Rlimit, Signal, setrlimit};
use seccompiler::{
    BpfProgram, SeccompAction, SeccompCmpArgLen, SeccompCmpOp, SeccompCondition, SeccompFilter,
    SeccompRule, TargetArch,
};

/// A sandbox step that failed; the child must exit.
#[derive(Debug, thiserror::Error)]
pub enum SandboxError {
    /// A `prctl` call failed.
    #[error("prctl {step}: {source}")]
    Prctl {
        /// Which call.
        step: &'static str,
        /// The kernel's answer.
        source: std::io::Error,
    },
    /// The process that spawned the child is no longer its parent.
    #[error("the parent process is gone")]
    ParentGone,
    /// A resource limit could not be set.
    #[error("rlimit {step}: {source}")]
    Rlimit {
        /// Which limit.
        step: &'static str,
        /// The kernel's answer.
        source: std::io::Error,
    },
    /// A descriptor other than stdin, stdout or stderr is open.
    #[error("unexpected open descriptor {0}")]
    UnexpectedDescriptor(i32),
    /// The list of open descriptors could not be read or understood.
    #[error("descriptor check: {0}")]
    Descriptors(String),
    /// Landlock is not available or the ruleset could not be applied.
    #[error("landlock: {0}")]
    Landlock(String),
    /// The seccomp filter could not be built or installed.
    #[error("seccomp: {0}")]
    Seccomp(String),
}

/// What the child restricts itself to.
#[derive(Debug, Clone)]
pub struct SandboxPolicy {
    /// `RLIMIT_CPU` in seconds: `max(30 s, duration / decode.min_rt_factor)`.
    pub cpu_seconds: u32,
    /// `RLIMIT_AS` in MiB (`decode.address_space_mib`).
    pub address_space_mib: u32,
    /// The pid of the process that spawned the child (`--parent-pid` on its command line). After
    /// `PR_SET_PDEATHSIG` the child compares it with `getppid()` and refuses to run if the parent
    /// already died (the signal only fires for deaths after it is set).
    pub parent_pid: Option<u32>,
    /// Files the child may read (design (b)'s spool file); empty for design (a).
    pub readable_files: Vec<PathBuf>,
}

/// Seconds between the soft CPU limit (SIGXCPU) and the hard one (SIGKILL from the kernel).
const CPU_HARD_MARGIN: u64 = 5;

/// Applies every step in order.
///
/// # Errors
/// [`SandboxError`] from the first step that fails; the caller must exit.
pub fn apply(policy: &SandboxPolicy) -> Result<(), SandboxError> {
    process_hardening(policy.parent_pid)?;
    limits(policy)?;
    verify_descriptors()?;
    landlock(&policy.readable_files)?;
    seccomp()
}

/// Step 1.
///
/// # Errors
/// [`SandboxError::Prctl`]; [`SandboxError::ParentGone`] when `expected_parent` is no longer the parent.
pub fn process_hardening(expected_parent: Option<u32>) -> Result<(), SandboxError> {
    let prctl = |step| {
        move |source| SandboxError::Prctl {
            step,
            source: source_io(source),
        }
    };
    rustix::thread::set_no_new_privs(true).map_err(prctl("no_new_privs"))?;
    rustix::process::set_dumpable_behavior(DumpableBehavior::NotDumpable)
        .map_err(prctl("dumpable"))?;
    rustix::process::set_parent_process_death_signal(Some(Signal::TERM))
        .map_err(prctl("pdeathsig"))?;
    // The signal covers deaths after this call; a parent that died before it left us re-parented.
    if let Some(expected) = expected_parent {
        let actual = rustix::process::getppid().map(|p| p.as_raw_nonzero().get());
        if actual.and_then(|p| u32::try_from(p).ok()) != Some(expected) {
            return Err(SandboxError::ParentGone);
        }
    }
    Ok(())
}

fn source_io(errno: rustix::io::Errno) -> std::io::Error {
    errno.into()
}

/// Step 2.
///
/// # Errors
/// [`SandboxError::Rlimit`].
pub fn limits(policy: &SandboxPolicy) -> Result<(), SandboxError> {
    let set = |step: &'static str, resource, soft: u64, hard: u64| {
        setrlimit(
            resource,
            Rlimit {
                current: Some(soft),
                maximum: Some(hard),
            },
        )
        .map_err(|e| SandboxError::Rlimit {
            step,
            source: source_io(e),
        })
    };
    let cpu = u64::from(policy.cpu_seconds);
    set("cpu", Resource::Cpu, cpu, cpu + CPU_HARD_MARGIN)?;
    let address_space = u64::from(policy.address_space_mib) << 20;
    set("as", Resource::As, address_space, address_space)?;
    set("nofile", Resource::Nofile, 16, 16)?;
    set("core", Resource::Core, 0, 0)?;
    set("fsize", Resource::Fsize, 0, 0)
}

/// Step 3.
///
/// # Errors
/// [`SandboxError::UnexpectedDescriptor`]; [`SandboxError::Descriptors`] when the listing cannot be
/// opened, read or parsed (an unreadable listing refuses, it never passes).
pub fn verify_descriptors() -> Result<(), SandboxError> {
    let fail =
        |what: &str, e: &dyn std::fmt::Display| SandboxError::Descriptors(format!("{what}: {e}"));
    let dir = rustix::fs::openat(
        rustix::fs::CWD,
        "/proc/self/fd",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|e| fail("cannot open /proc/self/fd", &e))?;
    // The listing's own handle is open while it is read; its number is known, not guessed.
    let listing_fd = dir.as_raw_fd();
    let entries = Dir::new(dir).map_err(|e| fail("cannot list /proc/self/fd", &e))?;
    let names = entries.map(|entry| {
        entry
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .map_err(std::io::Error::from)
    });
    check_descriptors(names, listing_fd)
}

/// The decision of [`verify_descriptors`], over the names in the listing.
fn check_descriptors(
    names: impl Iterator<Item = std::io::Result<String>>,
    listing_fd: i32,
) -> Result<(), SandboxError> {
    for name in names {
        let name = name.map_err(|e| SandboxError::Descriptors(format!("listing failed: {e}")))?;
        if name == "." || name == ".." {
            continue;
        }
        let fd: i32 = name
            .parse()
            .map_err(|_| SandboxError::Descriptors(format!("unexpected entry `{name}`")))?;
        if fd > 2 && fd != listing_fd {
            return Err(SandboxError::UnexpectedDescriptor(fd));
        }
    }
    Ok(())
}

/// The newest Landlock ABI whose filesystem rights are requested best effort.
const NEWEST_ABI: ABI = ABI::V5;

/// Step 4: no filesystem access, except read-only for `readable`.
///
/// # Errors
/// [`SandboxError::Landlock`] when the kernel lacks Landlock (ABI V1 is required) or the ruleset
/// cannot be built or applied.
pub fn landlock(readable: &[PathBuf]) -> Result<(), SandboxError> {
    let fail = |e: &dyn std::fmt::Display| SandboxError::Landlock(e.to_string());
    // ABI V1 is the floor and a hard requirement: a kernel without Landlock fails every decode
    // (fail closed, never an unsandboxed child). Rights of newer ABIs are added best effort, so a
    // newer kernel restricts more (truncate, ioctl on devices) and an older one still enforces V1.
    let mut ruleset = Ruleset::default()
        .set_compatibility(CompatLevel::HardRequirement)
        .handle_access(AccessFs::from_all(ABI::V1))
        .map_err(|e| fail(&e))?
        .set_compatibility(CompatLevel::BestEffort)
        .handle_access(AccessFs::from_all(NEWEST_ABI))
        .map_err(|e| fail(&e))?
        .create()
        .map_err(|e| fail(&e))?;
    for path in readable {
        let fd = PathFd::new(path).map_err(|e| fail(&e))?;
        ruleset = ruleset
            .add_rule(PathBeneath::new(fd, AccessFs::ReadFile))
            .map_err(|e| fail(&e))?;
    }
    let status = ruleset.restrict_self().map_err(|e| fail(&e))?;
    if status.ruleset == RulesetStatus::NotEnforced {
        return Err(SandboxError::Landlock(
            "the kernel does not enforce Landlock".into(),
        ));
    }
    Ok(())
}

/// Whether the text of `/proc/<pid>/status` shows a child that really is sandboxed: a seccomp
/// filter installed (`Seccomp: 2`) and no-new-privs set. The parent asks before it serves a
/// child's first read, so a binary that skipped [`apply`] never gets bytes.
pub fn status_confirms_sandbox(status: &str) -> bool {
    let field = |name: &str| {
        status
            .lines()
            .find_map(|line| line.strip_prefix(name))
            .map(str::trim)
    };
    field("Seccomp:") == Some("2") && field("NoNewPrivs:") == Some("1")
}

/// One allowed syscall and why.
pub struct Allowed {
    /// The syscall number on this architecture.
    pub nr: i64,
    /// The name, for diagnosis.
    pub name: &'static str,
    /// Why the decoder needs it.
    pub reason: &'static str,
}

macro_rules! allow {
    ($($name:ident: $reason:literal),* $(,)?) => {
        &[$(Allowed { nr: libc::$name, name: stringify!($name), reason: $reason }),*]
    };
}

/// The allow-list, one reason per syscall. Everything not here kills the process.
pub const ALLOWED: &[Allowed] = allow! {
    SYS_read: "read the channel (stdin) and the PCM pipe",
    SYS_readv: "vectored read on the channel",
    SYS_write: "write the channel (stdout)",
    SYS_writev: "vectored write on the channel",
    SYS_close: "close inherited descriptors",
    SYS_munmap: "allocator",
    SYS_mremap: "allocator growing a block",
    SYS_madvise: "allocator returning memory",
    SYS_brk: "allocator heap",
    SYS_futex: "mutexes, condition variables, thread join",
    SYS_set_robust_list: "glibc thread start",
    SYS_rseq: "glibc thread start",
    SYS_sched_yield: "spin backoff",
    SYS_sched_getaffinity: "libav counts CPUs before it chooses a thread count",
    SYS_gettid: "glibc, error reporting",
    SYS_getpid: "glibc abort() asks for its own pid before tgkill",
    SYS_clock_gettime: "timestamps",
    SYS_clock_nanosleep: "sleep",
    SYS_nanosleep: "sleep",
    SYS_gettimeofday: "timestamps",
    SYS_getrandom: "hash seeds",
    SYS_rt_sigaction: "SIGSEGV and SIGPIPE disposition",
    SYS_rt_sigprocmask: "signal masks in glibc",
    SYS_rt_sigreturn: "return from a signal handler",
    SYS_sigaltstack: "Rust's stack-overflow guard",
    SYS_exit: "thread exit",
    SYS_exit_group: "process exit",
    SYS_restart_syscall: "resume after a stop signal",
};

/// Allowed only with an argument condition (built in [`programs`]), one reason per syscall.
pub const RESTRICTED: &[Allowed] = allow! {
    SYS_mmap: "allocator and libav buffers; never PROT_EXEC (S8 to confirm libav needs no JIT)",
    SYS_mprotect: "allocator guard pages, thread stacks; never PROT_EXEC",
    SYS_recvfrom: "receive on the connected socketpair; no source address buffer",
    SYS_sendto: "send on the connected socketpair; no destination address",
};

/// `PROT_EXEC`.
const PROT_EXEC: u64 = 0x4;

/// A thread is a `clone` with exactly these flags set (what `pthread_create` passes, plus TLS and
/// tid bookkeeping bits that are not part of the mask).
const CLONE_THREAD_REQUIRED: u64 = 0x0000_0100 // CLONE_VM
    | 0x0000_0200 // CLONE_FS
    | 0x0000_0400 // CLONE_FILES
    | 0x0000_0800 // CLONE_SIGHAND
    | 0x0001_0000 // CLONE_THREAD
    | 0x0004_0000; // CLONE_SYSVSEM

/// `clone` flags a thread never carries: another process (`CLONE_PARENT`, `CLONE_VFORK`, no
/// `CLONE_THREAD` at all is caught by the required set), tracing, a pidfd, and every namespace.
const CLONE_THREAD_FORBIDDEN: u64 = 0x0000_1000 // CLONE_PIDFD
    | 0x0000_2000 // CLONE_PTRACE
    | 0x0000_4000 // CLONE_VFORK
    | 0x0000_8000 // CLONE_PARENT
    | 0x0002_0000 // CLONE_NEWNS
    | 0x0080_0000 // CLONE_UNTRACED
    | 0x0200_0000 // CLONE_NEWCGROUP
    | 0x0400_0000 // CLONE_NEWUTS
    | 0x0800_0000 // CLONE_NEWIPC
    | 0x1000_0000 // CLONE_NEWUSER
    | 0x2000_0000 // CLONE_NEWPID
    | 0x4000_0000; // CLONE_NEWNET

#[cfg(target_arch = "x86_64")]
const ARCH: TargetArch = TargetArch::x86_64;
#[cfg(target_arch = "aarch64")]
const ARCH: TargetArch = TargetArch::aarch64;

/// Builds the two filters: the one that makes `clone3` answer `ENOSYS`, so glibc falls back to
/// `clone`, whose flags the other can inspect, and the allow-list (kill by default).
///
/// # Errors
/// [`SandboxError::Seccomp`].
pub fn programs(own_pid: u32) -> Result<Vec<BpfProgram>, SandboxError> {
    let fail = |e: &dyn std::fmt::Display| SandboxError::Seccomp(e.to_string());
    let mut rules: BTreeMap<i64, Vec<SeccompRule>> =
        ALLOWED.iter().map(|a| (a.nr, Vec::new())).collect();
    // clone: a thread and nothing else (the idea of Chromium's RestrictCloneToThreads): every
    // required flag set and no forbidden one, so `fork`, `vfork`, `CLONE_PARENT` and every
    // namespace flag fall through to kill-process.
    let thread_only = SeccompCondition::new(
        0,
        SeccompCmpArgLen::Qword,
        SeccompCmpOp::MaskedEq(CLONE_THREAD_REQUIRED | CLONE_THREAD_FORBIDDEN),
        CLONE_THREAD_REQUIRED,
    )
    .map_err(|e| fail(&e))?;
    rules.insert(
        libc::SYS_clone,
        vec![SeccompRule::new(vec![thread_only]).map_err(|e| fail(&e))?],
    );
    rules.insert(libc::SYS_clone3, Vec::new());
    // No executable memory: mmap and mprotect take their protection in argument 2.
    for nr in [libc::SYS_mmap, libc::SYS_mprotect] {
        let not_exec = SeccompCondition::new(
            2,
            SeccompCmpArgLen::Dword,
            SeccompCmpOp::MaskedEq(PROT_EXEC),
            0,
        )
        .map_err(|e| fail(&e))?;
        rules.insert(
            nr,
            vec![SeccompRule::new(vec![not_exec]).map_err(|e| fail(&e))?],
        );
    }
    // The socketpair is connected: a send or receive never needs an address (argument 4).
    for nr in [libc::SYS_sendto, libc::SYS_recvfrom] {
        let no_address = SeccompCondition::new(4, SeccompCmpArgLen::Qword, SeccompCmpOp::Eq, 0)
            .map_err(|e| fail(&e))?;
        rules.insert(
            nr,
            vec![SeccompRule::new(vec![no_address]).map_err(|e| fail(&e))?],
        );
    }
    // abort(): glibc raises SIGABRT with tgkill(own pid, tid, SIGABRT). Without this a failed
    // allocation under RLIMIT_AS dies of the filter and reads as a seccomp kill. Only the child's
    // own process and only SIGABRT: it cannot signal the parent or anything else.
    let own_process = SeccompCondition::new(
        0,
        SeccompCmpArgLen::Dword,
        SeccompCmpOp::Eq,
        u64::from(own_pid),
    )
    .map_err(|e| fail(&e))?;
    let abort_signal = SeccompCondition::new(2, SeccompCmpArgLen::Dword, SeccompCmpOp::Eq, 6)
        .map_err(|e| fail(&e))?;
    rules.insert(
        libc::SYS_tgkill,
        vec![SeccompRule::new(vec![own_process, abort_signal]).map_err(|e| fail(&e))?],
    );
    let allow_list = SeccompFilter::new(
        rules,
        SeccompAction::KillProcess,
        SeccompAction::Allow,
        ARCH,
    )
    .map_err(|e| fail(&e))?;
    let enosys = SeccompFilter::new(
        BTreeMap::from([(libc::SYS_clone3, Vec::new())]),
        SeccompAction::Allow,
        SeccompAction::Errno(libc::ENOSYS.unsigned_abs()),
        ARCH,
    )
    .map_err(|e| fail(&e))?;
    // The allow-list goes in last: installing a filter calls `prctl`, which it does not allow.
    Ok(vec![
        BpfProgram::try_from(enosys).map_err(|e| fail(&e))?,
        BpfProgram::try_from(allow_list).map_err(|e| fail(&e))?,
    ])
}

/// Step 5: installs the filters on every thread of the process.
///
/// # Errors
/// [`SandboxError::Seccomp`].
pub fn seccomp() -> Result<(), SandboxError> {
    let own_pid = u32::try_from(rustix::process::getpid().as_raw_nonzero().get()).unwrap_or(0);
    for program in programs(own_pid)? {
        seccompiler::apply_filter_all_threads(&program)
            .map_err(|e| SandboxError::Seccomp(e.to_string()))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_allow_list_has_no_network_file_exec_or_signal_syscalls() {
        let allowed: Vec<i64> = ALLOWED.iter().chain(RESTRICTED).map(|a| a.nr).collect();
        let mut forbidden = vec![
            libc::SYS_socket,
            libc::SYS_connect,
            libc::SYS_bind,
            libc::SYS_accept,
            libc::SYS_openat,
            libc::SYS_execve,
            libc::SYS_kill,
            libc::SYS_tgkill,
            libc::SYS_ptrace,
            libc::SYS_process_vm_readv,
            libc::SYS_process_vm_writev,
            libc::SYS_prctl,
            libc::SYS_unshare,
            libc::SYS_setns,
            libc::SYS_clone,
            libc::SYS_clone3,
        ];
        #[cfg(target_arch = "x86_64")]
        forbidden.extend([libc::SYS_open, libc::SYS_fork, libc::SYS_vfork]);
        for nr in forbidden {
            assert!(
                !allowed.contains(&nr),
                "syscall {nr} must not be in the plain allow-list"
            );
        }
    }

    fn names(list: &[&str]) -> impl Iterator<Item = std::io::Result<String>> {
        list.iter()
            .map(|n| Ok((*n).to_owned()))
            .collect::<Vec<_>>()
            .into_iter()
    }

    #[test]
    fn the_status_check_wants_a_filter_and_no_new_privs() {
        let status = |seccomp: &str, nnp: &str| {
            format!("Name:\tx\nNoNewPrivs:\t{nnp}\nSeccomp:\t{seccomp}\nSeccomp_filters:\t2\n")
        };
        assert!(status_confirms_sandbox(&status("2", "1")));
        assert!(!status_confirms_sandbox(&status("0", "1")), "no filter");
        assert!(
            !status_confirms_sandbox(&status("1", "1")),
            "strict mode is not our filter"
        );
        assert!(
            !status_confirms_sandbox(&status("2", "0")),
            "privileges can still grow"
        );
        assert!(!status_confirms_sandbox("Name:\tx\n"), "fields missing");
        assert!(!status_confirms_sandbox(""));
    }

    #[test]
    fn only_stdio_and_the_listing_handle_may_be_open() {
        assert!(check_descriptors(names(&[".", "..", "0", "1", "2", "3"]), 3).is_ok());
        assert!(matches!(
            check_descriptors(names(&["0", "1", "2", "3", "7"]), 3),
            Err(SandboxError::UnexpectedDescriptor(7))
        ));
    }

    #[test]
    fn a_listing_that_cannot_be_read_or_parsed_refuses_instead_of_passing() {
        let broken = vec![
            Ok("0".to_owned()),
            Err(std::io::Error::other("getdents failed")),
        ];
        assert!(matches!(
            check_descriptors(broken.into_iter(), 3),
            Err(SandboxError::Descriptors(_))
        ));
        assert!(matches!(
            check_descriptors(names(&["0", "not-a-number"]), 3),
            Err(SandboxError::Descriptors(_))
        ));
    }

    #[test]
    fn every_entry_states_its_reason_and_the_filters_compile() {
        assert!(
            ALLOWED
                .iter()
                .chain(RESTRICTED)
                .all(|a| !a.reason.is_empty() && a.name.starts_with("SYS_"))
        );
        let mut numbers: Vec<i64> = ALLOWED.iter().chain(RESTRICTED).map(|a| a.nr).collect();
        numbers.sort_unstable();
        numbers.dedup();
        assert_eq!(
            numbers.len(),
            ALLOWED.len() + RESTRICTED.len(),
            "no duplicates"
        );
        assert_eq!(programs(std::process::id()).unwrap().len(), 2);
    }
}
