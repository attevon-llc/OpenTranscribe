//! The sandbox the media child runs under, entered between `fork` and `exec`.
//!
//! The child is the ffmpeg CLI (decision record DR-4, design (b)), so it cannot sandbox itself:
//! the parent builds everything that allocates (`Prepared::new`: the Landlock ruleset and the
//! seccomp programs) before it forks, and the forked child only makes system calls
//! (`Prepared::enter`, called from `pre_exec`), in this order, each fatal if it fails:
//!
//! 1. resource limits: `RLIMIT_CPU` (soft, the hard limit five seconds later), `RLIMIT_AS`,
//!    `RLIMIT_NOFILE`, `RLIMIT_CORE = 0`, `RLIMIT_FSIZE` (0, or the output cap of a child that
//!    writes one file);
//! 2. `PR_SET_NO_NEW_PRIVS`, `PR_SET_PDEATHSIG = SIGTERM`, and a check that the parent is still
//!    the process that forked (the signal only covers deaths after it is set);
//! 3. Landlock: execute and read only the runtime (the ffmpeg binary, its libraries and the
//!    loader), read only the input spool file, write only the output file; with ABI 4, no TCP
//!    bind or connect either;
//! 4. seccomp, two filters: `clone3` answers `ENOSYS` (glibc falls back to `clone`, whose flags
//!    the second filter can read), and a deny-list whose every entry kills the process: no
//!    socket of any kind, no `fork`/`vfork` or non-thread `clone`, no `ptrace` or
//!    `process_vm_*`, no signal to another process, no namespace, mount, module, BPF, keyring or
//!    io_uring call.
//!
//! A deny-list and not the allow-list of the self-sandboxing design: the filter is installed
//! before `execve`, so it must let the dynamic loader map libraries executable and let ffmpeg open
//! its input, which an allow-list of a decoder's steady state forbids. What it may touch is
//! bounded by Landlock instead. A separate UID is not used: the engine container runs non-root
//! with every capability dropped, and with no-new-privs a same-UID child can neither gain
//! privileges nor, through the filter, signal, trace or read its parent.
//!
//! The filter and the ruleset survive `execve` (seccomp(2), landlock(7)); the parent confirms both
//! from `/proc/<pid>/status` before it hands the child one byte ([`status_confirms_sandbox`]).
//!
//! Docs: seccomp(2), prctl(2), setrlimit(2), landlock(7), `seccompiler` 0.5.0 and `landlock`
//! 0.4.8 on docs.rs, `std::os::unix::process::CommandExt::pre_exec`.

use std::collections::BTreeMap;
use std::io;
use std::os::fd::{AsRawFd as _, OwnedFd};
use std::path::PathBuf;

use landlock::{
    ABI, Access, AccessFs, AccessNet, CompatLevel, Compatible, PathBeneath, PathFd, Ruleset,
    RulesetAttr, RulesetCreatedAttr,
};
use rustix::process::{Resource, Rlimit, Signal, setrlimit};
use seccompiler::{
    BpfProgram, SeccompAction, SeccompCmpArgLen, SeccompCmpOp, SeccompCondition, SeccompFilter,
    SeccompRule, TargetArch,
};

/// The sandbox could not be prepared; the child is never started.
#[derive(Debug, thiserror::Error)]
pub(crate) enum SandboxError {
    /// Landlock is not available or the ruleset could not be built.
    #[error("landlock: {0}")]
    Landlock(String),
    /// The seccomp filter could not be built.
    #[error("seccomp: {0}")]
    Seccomp(String),
}

/// What the child is restricted to.
#[derive(Debug, Clone, Default)]
pub struct SandboxPolicy {
    /// `RLIMIT_CPU` in seconds.
    pub cpu_seconds: u32,
    /// `RLIMIT_AS` in MiB.
    pub address_space_mib: u32,
    /// Files and directories the child may execute and read: the program, its libraries and the
    /// dynamic loader. Paths that do not exist are skipped.
    pub runtime_paths: Vec<PathBuf>,
    /// Files the child may read (an input spool file).
    pub readable_files: Vec<PathBuf>,
    /// The file the child may write, if it writes one (created by the parent beforehand).
    pub writable_file: Option<PathBuf>,
    /// `RLIMIT_FSIZE` in bytes for a child with a writable file; 0 for any other.
    pub max_output_bytes: u64,
    /// Device files the child may open read-write and `ioctl` (the GPU profile's
    /// `/dev/nvidia*`); empty for a CPU child.
    pub devices: Vec<PathBuf>,
    /// The GPU profile. `cuInit` binds and listens on an abstract UNIX socket
    /// (`@cuda-uvmfd-<ns>-<pid>`, for CUDA IPC) and fails without it, and tries `connect` to the
    /// MPS control and Nsight sockets, carrying on when they are absent (traced on GPU 1,
    /// driver 620.70). So a UNIX socket, its `bind` and `listen` are allowed (Landlock refuses a
    /// pathname `bind`: no `MakeSock` right is granted), `connect` answers `EACCES` (no peer is
    /// ever reached), and any other socket and `accept` still kill the child. The child also
    /// reads its own `/proc/<pid>` (`maps`, `status`), which `cuInit` needs.
    pub gpu: bool,
    /// The niceness the child runs at (`setpriority(2)`), at least: a parent that is nicer
    /// already keeps its own (an unprivileged process cannot lower its niceness). 0 leaves the
    /// child as it is.
    pub nice: i32,
}

/// Seconds between the soft CPU limit (SIGXCPU) and the hard one (SIGKILL from the kernel).
const CPU_HARD_MARGIN: u64 = 5;

/// Descriptors the child may hold: stdio, the libraries while they load, ffmpeg's input and
/// output.
const MAX_FILES: u64 = 64;

/// `CLONE_THREAD`: a `clone` without it creates a process.
const CLONE_THREAD: u64 = 0x0001_0000;

/// The newest Landlock ABI whose rights are requested best effort.
const NEWEST_ABI: ABI = ABI::V5;

/// One denied syscall and why.
#[derive(Debug)]
pub(crate) struct Denied {
    /// The syscall number on this architecture.
    pub nr: i64,
    /// The name, for diagnosis.
    #[cfg(test)]
    pub name: &'static str,
    /// Why the child must not make it.
    #[cfg(test)]
    pub reason: &'static str,
}

macro_rules! deny {
    ($($name:ident: $reason:literal),* $(,)?) => {
        &[$(Denied {
            nr: libc::$name,
            #[cfg(test)]
            name: stringify!($name),
            #[cfg(test)]
            reason: $reason,
        }),*]
    };
}

/// Syscalls that kill the child, unconditionally.
pub(crate) const DENIED: &[Denied] = deny! {
    SYS_socket: "no network and no local sockets",
    SYS_socketpair: "no new channels",
    SYS_connect: "no network",
    SYS_bind: "no network",
    SYS_listen: "no network",
    SYS_accept: "no network",
    SYS_accept4: "no network",
    SYS_sendmsg: "no descriptor passing",
    SYS_recvmsg: "no descriptor passing",
    SYS_execveat: "the one exec is the parent's execve",
    SYS_ptrace: "cannot trace anything",
    SYS_process_vm_readv: "cannot read another process",
    SYS_process_vm_writev: "cannot write another process",
    SYS_kill: "cannot signal another process",
    SYS_tkill: "cannot signal another process",
    SYS_pidfd_open: "cannot reach another process",
    SYS_pidfd_send_signal: "cannot signal another process",
    SYS_pidfd_getfd: "cannot take another process's descriptors",
    SYS_kcmp: "cannot inspect another process",
    SYS_unshare: "no namespaces",
    SYS_setns: "no namespaces",
    SYS_mount: "no mounts",
    SYS_umount2: "no mounts",
    SYS_pivot_root: "no mounts",
    SYS_chroot: "no root change",
    SYS_bpf: "no BPF",
    SYS_perf_event_open: "no perf events",
    SYS_keyctl: "no keyring",
    SYS_add_key: "no keyring",
    SYS_request_key: "no keyring",
    SYS_userfaultfd: "no userfaultfd",
    SYS_io_uring_setup: "no io_uring (bypasses the filter)",
    SYS_io_uring_enter: "no io_uring (bypasses the filter)",
    SYS_io_uring_register: "no io_uring (bypasses the filter)",
    SYS_open_by_handle_at: "no handle opens (escape Landlock)",
    SYS_name_to_handle_at: "no file handles",
    SYS_init_module: "no kernel modules",
    SYS_finit_module: "no kernel modules",
    SYS_delete_module: "no kernel modules",
    SYS_personality: "no personality change",
};

/// Syscalls denied on x86_64 only (they do not exist on aarch64).
#[cfg(target_arch = "x86_64")]
const DENIED_X86: &[Denied] = deny! {
    SYS_fork: "no new processes",
    SYS_vfork: "no new processes",
};
#[cfg(not(target_arch = "x86_64"))]
const DENIED_X86: &[Denied] = &[];

#[cfg(target_arch = "x86_64")]
const ARCH: TargetArch = TargetArch::x86_64;
#[cfg(target_arch = "aarch64")]
const ARCH: TargetArch = TargetArch::aarch64;

/// `struct landlock_path_beneath_attr` of `<linux/landlock.h>` (packed), for the one rule the
/// child adds itself ([`Prepared::enter`]).
#[repr(C, packed)]
struct PathBeneathAttr {
    allowed_access: u64,
    parent_fd: i32,
}

/// `LANDLOCK_RULE_PATH_BENEATH`.
const RULE_PATH_BENEATH: u32 = 1;
/// `LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR`.
const READ_FILE_AND_DIR: u64 = (1 << 2) | (1 << 3);

/// Everything the child needs, built in the parent before the fork.
pub(crate) struct Prepared {
    ruleset: OwnedFd,
    programs: Vec<BpfProgram>,
    limits: [(Resource, u64, u64); 5],
    nice: i32,
    parent_pid: i32,
    /// Grant the child read access to its own `/proc/<pid>` (the GPU profile).
    own_proc: bool,
}

impl std::fmt::Debug for Prepared {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Prepared")
            .field("ruleset", &self.ruleset)
            .field("programs", &self.programs.len())
            .field("nice", &self.nice)
            .field("parent_pid", &self.parent_pid)
            .field("own_proc", &self.own_proc)
            .finish_non_exhaustive()
    }
}

impl Prepared {
    /// Builds the Landlock ruleset and the seccomp programs for `policy`.
    ///
    /// # Errors
    /// [`SandboxError`] when Landlock is missing (ABI 1 is required: a kernel without it fails
    /// every child, never runs one unsandboxed) or a filter cannot be built.
    pub(crate) fn new(policy: &SandboxPolicy) -> Result<Self, SandboxError> {
        let parent_pid = i32::try_from(std::process::id()).unwrap_or(0);
        let cpu = u64::from(policy.cpu_seconds);
        let address_space = u64::from(policy.address_space_mib) << 20;
        let fsize = if policy.writable_file.is_some() {
            policy.max_output_bytes
        } else {
            0
        };
        Ok(Self {
            ruleset: ruleset(policy)?,
            programs: programs(u32::try_from(parent_pid).unwrap_or(0), policy.gpu)?,
            limits: [
                (Resource::Cpu, cpu, cpu + CPU_HARD_MARGIN),
                (Resource::As, address_space, address_space),
                (Resource::Nofile, MAX_FILES, MAX_FILES),
                (Resource::Core, 0, 0),
                (Resource::Fsize, fsize, fsize),
            ],
            nice: policy.nice,
            parent_pid,
            own_proc: policy.gpu,
        })
    }

    /// Enters the sandbox. Called in the forked child before `exec`: it makes system calls only
    /// (no allocation, no lock), as `pre_exec` requires.
    ///
    /// # Errors
    /// The first step that failed; the spawn then fails and nothing runs.
    #[expect(
        unsafe_code,
        reason = "landlock_add_rule and landlock_restrict_self have no safe wrapper that takes a \
                  borrowed ruleset"
    )]
    pub(crate) fn enter(&self) -> io::Result<()> {
        if self.own_proc {
            // The CUDA driver reads `/proc/self/maps` and `/proc/self/status` in `cuInit` and
            // fails without them. Only the child knows its pid, so it adds this rule itself:
            // `/proc/self` resolves to `/proc/<its pid>`, which `execve` keeps. First, while the
            // inherited descriptors may still number more than `RLIMIT_NOFILE` allows.
            let own = rustix::fs::open(
                c"/proc/self",
                rustix::fs::OFlags::PATH
                    | rustix::fs::OFlags::DIRECTORY
                    | rustix::fs::OFlags::CLOEXEC,
                rustix::fs::Mode::empty(),
            )?;
            let attr = PathBeneathAttr {
                allowed_access: READ_FILE_AND_DIR,
                parent_fd: own.as_raw_fd(),
            };
            // SAFETY: `attr` is a live `landlock_path_beneath_attr` for the call's duration,
            // `own` and the ruleset are open descriptors, and the flags are 0 (landlock(7)).
            let rc = unsafe {
                libc::syscall(
                    libc::SYS_landlock_add_rule,
                    self.ruleset.as_raw_fd(),
                    RULE_PATH_BENEATH,
                    &raw const attr,
                    0_u32,
                )
            };
            if rc != 0 {
                return Err(io::Error::last_os_error());
            }
        }
        for (resource, soft, hard) in self.limits {
            setrlimit(
                resource,
                Rlimit {
                    current: Some(soft),
                    maximum: Some(hard),
                },
            )?;
        }
        // Playback children must not take CPU from live work. Raise only: lowering the
        // niceness of an already nicer parent needs a privilege the child does not have.
        if self.nice > rustix::process::getpriority_process(None)? {
            rustix::process::setpriority_process(None, self.nice)?;
        }
        rustix::thread::set_no_new_privs(true)?;
        rustix::process::set_parent_process_death_signal(Some(Signal::TERM))?;
        let parent = rustix::process::getppid().map_or(0, |p| p.as_raw_nonzero().get());
        if parent != self.parent_pid {
            return Err(io::Error::other("the parent process is gone"));
        }
        // SAFETY: the descriptor is the ruleset built by `ruleset`, open for the lifetime of
        // `self`; the call reads nothing else and takes no flags.
        let rc = unsafe {
            libc::syscall(
                libc::SYS_landlock_restrict_self,
                self.ruleset.as_raw_fd(),
                0_u32,
            )
        };
        if rc != 0 {
            return Err(io::Error::last_os_error());
        }
        for program in &self.programs {
            seccompiler::apply_filter(program).map_err(|e| match e {
                seccompiler::Error::Prctl(io) | seccompiler::Error::Seccomp(io) => io,
                _ => io::Error::other("seccomp"),
            })?;
        }
        Ok(())
    }
}

fn ruleset(policy: &SandboxPolicy) -> Result<OwnedFd, SandboxError> {
    let fail = |e: &dyn std::fmt::Display| SandboxError::Landlock(e.to_string());
    let mut created = Ruleset::default()
        .set_compatibility(CompatLevel::HardRequirement)
        .handle_access(AccessFs::from_all(ABI::V1))
        .map_err(|e| fail(&e))?
        .set_compatibility(CompatLevel::BestEffort)
        .handle_access(AccessFs::from_all(NEWEST_ABI))
        .map_err(|e| fail(&e))?
        .handle_access(AccessNet::from_all(NEWEST_ABI))
        .map_err(|e| fail(&e))?
        .create()
        .map_err(|e| fail(&e))?;
    let rules = policy
        .runtime_paths
        .iter()
        .filter(|p| p.exists())
        .map(|p| (p, AccessFs::from_read(NEWEST_ABI)))
        .chain(
            policy
                .readable_files
                .iter()
                .map(|p| (p, AccessFs::ReadFile.into())),
        )
        .chain(policy.writable_file.iter().map(|p| {
            (
                p,
                AccessFs::ReadFile | AccessFs::WriteFile | AccessFs::Truncate,
            )
        }))
        // `IoctlDev` (ABI 5) is handled best effort: on an older kernel ioctl is not restricted.
        .chain(policy.devices.iter().filter(|p| p.exists()).map(|p| {
            (
                p,
                AccessFs::ReadFile | AccessFs::WriteFile | AccessFs::IoctlDev,
            )
        }));
    for (path, access) in rules {
        let fd = PathFd::new(path).map_err(|e| fail(&e))?;
        created = created
            .add_rule(PathBeneath::new(fd, access))
            .map_err(|e| fail(&e))?;
    }
    let fd: Option<OwnedFd> = created.into();
    fd.ok_or_else(|| SandboxError::Landlock("the kernel does not support Landlock".into()))
}

/// Builds the filters: `clone3` answers `ENOSYS` (and, for `gpu`, `connect` answers `EACCES`),
/// then the deny-list (allow by default). Of two filters' actions the kernel takes the one of
/// highest precedence (seccomp(2)), so what the GPU profile answers or allows is taken off the
/// deny-list rather than only answered in an earlier filter.
///
/// # Errors
/// [`SandboxError::Seccomp`].
pub(crate) fn programs(parent_pid: u32, gpu: bool) -> Result<Vec<BpfProgram>, SandboxError> {
    let fail = |e: &dyn std::fmt::Display| SandboxError::Seccomp(e.to_string());
    let mut rules: BTreeMap<i64, Vec<SeccompRule>> = DENIED
        .iter()
        .chain(DENIED_X86)
        .map(|d| (d.nr, Vec::new()))
        .collect();
    // clone without CLONE_THREAD is a new process.
    let not_a_thread = SeccompCondition::new(
        0,
        SeccompCmpArgLen::Qword,
        SeccompCmpOp::MaskedEq(CLONE_THREAD),
        0,
    )
    .map_err(|e| fail(&e))?;
    rules.insert(
        libc::SYS_clone,
        vec![SeccompRule::new(vec![not_a_thread]).map_err(|e| fail(&e))?],
    );
    // tgkill on the engine itself; the child's own abort() (tgkill on its own pid) stays allowed.
    let at_parent = SeccompCondition::new(
        0,
        SeccompCmpArgLen::Dword,
        SeccompCmpOp::Eq,
        u64::from(parent_pid),
    )
    .map_err(|e| fail(&e))?;
    rules.insert(
        libc::SYS_tgkill,
        vec![SeccompRule::new(vec![at_parent]).map_err(|e| fail(&e))?],
    );
    let unix_domain = |op| {
        SeccompCondition::new(
            0,
            SeccompCmpArgLen::Dword,
            op,
            libc::AF_UNIX.unsigned_abs().into(),
        )
        .and_then(|c| SeccompRule::new(vec![c]))
        .map_err(|e| fail(&e))
    };
    let mut refused = BTreeMap::new();
    if gpu {
        rules.insert(libc::SYS_socket, vec![unix_domain(SeccompCmpOp::Ne)?]);
        rules.remove(&libc::SYS_bind);
        rules.remove(&libc::SYS_listen);
        rules.remove(&libc::SYS_connect);
        refused.insert(libc::SYS_connect, Vec::new());
    }
    let deny_list = SeccompFilter::new(
        rules,
        SeccompAction::Allow,
        SeccompAction::KillProcess,
        ARCH,
    )
    .map_err(|e| fail(&e))?;
    // One filter has one match action: `clone3` gets ENOSYS and `connect` EACCES from separate
    // filters.
    let errno = |map, errno: i32| {
        SeccompFilter::new(
            map,
            SeccompAction::Allow,
            SeccompAction::Errno(errno.unsigned_abs()),
            ARCH,
        )
        .and_then(BpfProgram::try_from)
        .map_err(|e| fail(&e))
    };
    let mut out = vec![errno(
        BTreeMap::from([(libc::SYS_clone3, Vec::new())]),
        libc::ENOSYS,
    )?];
    if !refused.is_empty() {
        out.push(errno(refused, libc::EACCES)?);
    }
    out.push(BpfProgram::try_from(deny_list).map_err(|e| fail(&e))?);
    Ok(out)
}

/// Whether the text of `/proc/<pid>/status` shows a child that really is sandboxed: a seccomp
/// filter installed (`Seccomp: 2`) and no-new-privs set. The parent asks before it gives a child
/// its first byte, so a spawn that skipped `Prepared::enter` never gets media.
pub fn status_confirms_sandbox(status: &str) -> bool {
    let field = |name: &str| {
        status
            .lines()
            .find_map(|line| line.strip_prefix(name))
            .map(str::trim)
    };
    field("Seccomp:") == Some("2") && field("NoNewPrivs:") == Some("1")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_deny_list_covers_network_processes_and_escapes() {
        let denied: Vec<i64> = DENIED.iter().chain(DENIED_X86).map(|d| d.nr).collect();
        let mut required = vec![
            libc::SYS_socket,
            libc::SYS_connect,
            libc::SYS_bind,
            libc::SYS_ptrace,
            libc::SYS_process_vm_writev,
            libc::SYS_kill,
            libc::SYS_unshare,
            libc::SYS_io_uring_setup,
        ];
        #[cfg(target_arch = "x86_64")]
        required.extend([libc::SYS_fork, libc::SYS_vfork]);
        for nr in required {
            assert!(denied.contains(&nr), "syscall {nr} must be denied");
        }
        assert!(
            DENIED
                .iter()
                .chain(DENIED_X86)
                .all(|d| !d.reason.is_empty() && d.name.starts_with("SYS_"))
        );
        assert_eq!(programs(1, false).map(|p| p.len()).ok(), Some(2));
        assert_eq!(programs(1, true).map(|p| p.len()).ok(), Some(3));
    }

    #[test]
    fn the_status_check_wants_a_filter_and_no_new_privs() {
        let status = |seccomp: &str, nnp: &str| {
            format!("Name:\tx\nNoNewPrivs:\t{nnp}\nSeccomp:\t{seccomp}\nSeccomp_filters:\t2\n")
        };
        assert!(status_confirms_sandbox(&status("2", "1")));
        assert!(!status_confirms_sandbox(&status("0", "1")), "no filter");
        assert!(!status_confirms_sandbox(&status("1", "1")), "strict mode");
        assert!(
            !status_confirms_sandbox(&status("2", "0")),
            "privileges can grow"
        );
        assert!(!status_confirms_sandbox(""));
    }
}
