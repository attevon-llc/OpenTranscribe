//! The sandbox, from the outside: a probe process is started in it, as the media child is, and
//! then misbehaves.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

use std::os::unix::process::ExitStatusExt as _;
use std::path::PathBuf;
use std::process::ExitStatus;

use ot_engine_audio::child::{ChildCommand, spawn_child};
use ot_engine_audio::sandbox::{SandboxPolicy, status_confirms_sandbox};
use tokio::io::{AsyncReadExt as _, AsyncWriteExt as _};

const PROBE: &str = env!("CARGO_BIN_EXE_sandbox-probe");
const SIGSYS: i32 = 31;
const SIGXCPU: i32 = 24;
const SIGABRT: i32 = 6;

fn policy(cpu_seconds: u32) -> SandboxPolicy {
    SandboxPolicy {
        cpu_seconds,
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
    }
}

async fn run_with(policy: SandboxPolicy, args: &[&str], stdin: &[u8]) -> (ExitStatus, Vec<u8>) {
    let command = ChildCommand {
        program: PROBE.into(),
        args: args.iter().map(Into::into).collect(),
        env: vec![("OT_PROBE".into(), "1".into())],
        sandbox: policy,
    };
    let mut spawned = spawn_child(&command).await.unwrap();
    let pid = spawned.child.id().unwrap();
    let status = std::fs::read_to_string(format!("/proc/{pid}/status")).unwrap_or_default();
    // A probe that already ended (gone, a zombie, or being killed by the filter: `Seccomp: 3`,
    // SECCOMP_MODE_DEAD) has nothing to show; one that runs must show the sandbox.
    let ended = status.is_empty() || status.contains("State:\tZ") || status.contains("Seccomp:\t3");
    assert!(ended || status_confirms_sandbox(&status), "{status}");
    let mut input = spawned.child.stdin.take().unwrap();
    let _ = input.write_all(stdin).await;
    drop(input);
    let mut out = Vec::new();
    spawned
        .child
        .stdout
        .take()
        .unwrap()
        .read_to_end(&mut out)
        .await
        .unwrap();
    (spawned.child.wait().await.unwrap(), out)
}

async fn run(args: &[&str], stdin: &[u8]) -> (ExitStatus, Vec<u8>) {
    run_with(policy(30), args, stdin).await
}

#[tokio::test]
async fn a_sandboxed_process_can_still_do_its_job_with_only_its_environment() {
    let (status, out) = run(&["echo"], b"decode me").await;
    assert!(status.success(), "{status:?}");
    assert_eq!(out, b"DECODE ME");
    let (status, out) = run(&["env"], b"").await;
    assert!(status.success(), "{status:?}");
    assert_eq!(out, b"1\n", "only the variables the command names");
}

#[tokio::test]
async fn the_child_cannot_open_a_socket() {
    for mode in ["socket", "unix-socket"] {
        let (status, _) = run(&[mode], b"").await;
        assert_eq!(status.signal(), Some(SIGSYS), "{mode}: {status:?}");
    }
}

#[tokio::test]
async fn the_gpu_profile_binds_an_abstract_unix_socket_and_connects_nowhere() {
    let gpu = || SandboxPolicy {
        gpu: true,
        ..policy(30)
    };
    let (status, _) = run_with(gpu(), &["unix-bind-abstract"], b"").await;
    assert!(status.success(), "the CUDA driver's own socket: {status:?}");
    let (status, _) = run_with(gpu(), &["unix-socket"], b"").await;
    assert_eq!(status.code(), Some(1), "connect answers EACCES: {status:?}");
    let (status, _) = run_with(gpu(), &["socket"], b"").await;
    assert_eq!(
        status.signal(),
        Some(SIGSYS),
        "any other socket: {status:?}"
    );
    let (status, _) = run(&["unix-bind-abstract"], b"").await;
    assert_eq!(
        status.signal(),
        Some(SIGSYS),
        "not outside the GPU profile: {status:?}"
    );
}

#[tokio::test]
async fn the_gpu_profile_reads_its_own_proc_entry_and_no_other() {
    let gpu = || SandboxPolicy {
        gpu: true,
        ..policy(30)
    };
    let (status, _) = run_with(gpu(), &["read", "/proc/self/status"], b"").await;
    assert!(status.success(), "its own /proc/<pid>: {status:?}");
    let parent = format!("/proc/{}/status", std::process::id());
    let (status, _) = run_with(gpu(), &["read", &parent], b"").await;
    assert_eq!(status.code(), Some(1), "the engine's: {status:?}");
    let (status, _) = run(&["read", "/proc/self/status"], b"").await;
    assert_eq!(
        status.code(),
        Some(1),
        "not outside the GPU profile: {status:?}"
    );
}

#[tokio::test]
async fn the_child_cannot_fork_or_signal_its_parent() {
    for mode in ["fork", "signal-parent"] {
        let (status, _) = run(&[mode], b"").await;
        assert_eq!(status.signal(), Some(SIGSYS), "{mode}: {status:?}");
    }
}

#[tokio::test]
async fn landlock_denies_every_file_except_the_ones_granted() {
    let (status, _) = run(&["read", "/etc/hostname"], b"").await;
    assert_eq!(status.code(), Some(1), "an ungranted file: {status:?}");
    let granted = tempfile::NamedTempFile::new().unwrap();
    let path = granted.path().to_str().unwrap();
    let mut p = policy(30);
    p.readable_files.push(granted.path().to_owned());
    let (status, _) = run_with(p, &["read", path], b"").await;
    assert!(status.success(), "a granted file: {status:?}");
    let (status, _) = run(&["write", path], b"").await;
    assert_eq!(
        status.code(),
        Some(1),
        "no write without a grant: {status:?}"
    );
}

#[tokio::test]
async fn the_cpu_limit_ends_only_the_child() {
    let (status, _) = run_with(policy(1), &["cpu"], b"").await;
    assert_eq!(status.signal(), Some(SIGXCPU), "{status:?}");
}

#[tokio::test]
async fn an_aborting_child_dies_of_sigabrt_not_of_the_filter() {
    let (status, _) = run(&["abort"], b"").await;
    assert_eq!(status.signal(), Some(SIGABRT), "{status:?}");
}

/// The nice value of process `pid`: field 19 of `/proc/<pid>/stat`, counted after the command
/// name, which may itself hold spaces and parentheses (proc(5)).
fn nice_of(pid: u32) -> i32 {
    let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).unwrap();
    let after_comm = &stat[stat.rfind(')').unwrap() + 2..];
    after_comm.split(' ').nth(16).unwrap().parse().unwrap()
}

#[tokio::test]
async fn the_child_runs_at_least_as_nice_as_the_policy_says() {
    let parent = nice_of(std::process::id());
    let mut p = policy(30);
    p.nice = 10;
    let command = ChildCommand {
        program: PROBE.into(),
        args: vec!["echo".into()],
        env: vec![("OT_PROBE".into(), "1".into())],
        sandbox: p,
    };
    let mut spawned = spawn_child(&command).await.unwrap();
    let niceness = nice_of(spawned.child.id().unwrap());
    drop(spawned.child.stdin.take());
    spawned.child.wait().await.unwrap();
    // An unprivileged process cannot lower its niceness: a parent already nicer than the
    // policy stays where it is.
    assert_eq!(niceness, parent.max(10));
}
