//! The sandbox, from the outside: a probe process applies it to itself and then misbehaves.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

use std::io::Write as _;
use std::os::unix::process::ExitStatusExt as _;
use std::process::{Command, ExitStatus, Stdio};

const PROBE: &str = env!("CARGO_BIN_EXE_sandbox-probe");
const SIGSYS: i32 = 31;
const SIGXCPU: i32 = 24;

fn run(args: &[&str], stdin: &[u8]) -> (ExitStatus, Vec<u8>) {
    // The probe refuses any descriptor above 2, and this test binary may have inherited one (a
    // `flock` wrapper's lock file); the engine's spawn clears them the same way.
    ot_engine_audio::child::close_inherited_on_exec().unwrap();
    let mut child = Command::new(PROBE)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(stdin).unwrap();
    let output = child.wait_with_output().unwrap();
    (output.status, output.stdout)
}

#[test]
fn a_sandboxed_process_can_still_do_its_job() {
    let (status, out) = run(&["echo"], b"decode me");
    assert!(status.success(), "{status:?}");
    assert_eq!(out, b"DECODE ME");
}

#[test]
fn the_child_cannot_open_a_socket() {
    let (status, _) = run(&["socket"], b"");
    assert_eq!(status.signal(), Some(SIGSYS), "{status:?}");
}

#[test]
fn the_child_cannot_open_a_file() {
    let (status, _) = run(&["open"], b"");
    assert_eq!(status.signal(), Some(SIGSYS), "{status:?}");
}

#[test]
fn landlock_denies_every_path_except_the_files_it_was_given() {
    let allowed = tempfile::NamedTempFile::new().unwrap();
    let (status, _) = run(&["landlock", allowed.path().to_str().unwrap()], b"");
    assert!(status.success(), "{status:?}");
    let (status, _) = run(&["landlock"], b"");
    assert!(
        status.success(),
        "no readable file: everything is denied, {status:?}"
    );
}

#[test]
fn cpu_limit_kills_only_the_child() {
    let (status, _) = run(&["cpu"], b"");
    assert_eq!(status.signal(), Some(SIGXCPU), "{status:?}");
}

#[test]
fn an_inherited_descriptor_is_refused_not_ignored() {
    let (status, _) = run(&["stray-fd"], b"");
    assert!(status.success(), "{status:?}");
}

#[test]
fn the_child_cannot_fork() {
    let (status, _) = run(&["fork"], b"");
    assert_eq!(status.signal(), Some(SIGSYS), "{status:?}");
}

#[test]
fn an_aborting_child_dies_of_sigabrt_not_of_the_filter() {
    // A failed allocation under RLIMIT_AS ends in abort(); that must not read as a seccomp kill.
    let (status, _) = run(&["abort"], b"");
    assert_eq!(status.signal(), Some(6), "{status:?}");
}

#[test]
fn memory_can_not_become_executable_and_sockets_take_no_address() {
    for mode in ["exec-map", "exec-protect", "sendto-addr"] {
        let (status, _) = run(&[mode], b"");
        assert_eq!(status.signal(), Some(SIGSYS), "{mode}: {status:?}");
    }
}

#[test]
fn a_child_refuses_to_run_when_its_parent_is_not_the_expected_one() {
    let me = std::process::id().to_string();
    let wrong = (std::process::id() + 1).to_string();
    let (status, _) = run(&["ppid", &me], b"");
    assert!(status.success(), "the right parent passes: {status:?}");
    let (status, _) = run(&["ppid", &wrong], b"");
    assert_eq!(
        status.code(),
        Some(1),
        "a wrong parent is refused: {status:?}"
    );
}
