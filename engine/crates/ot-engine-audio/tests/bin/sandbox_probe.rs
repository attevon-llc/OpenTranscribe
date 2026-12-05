//! Applies the sandbox to itself, then tries something. The test reads how it ended.
//!
//! `sandbox_probe <mode> [path]`. Exit code 0 means the mode behaved as intended; a kernel kill
//! shows as the signal in the exit status.

use std::io::{Read, Write};

use std::path::PathBuf;
use std::process::ExitCode;
use tokio::io::AsyncReadExt;

use ot_engine_audio::child::{ChildCommand, spawn};
use ot_engine_audio::sandbox::{
    SandboxError, SandboxPolicy, apply, landlock, limits, process_hardening,
};

fn parent_pid(arg: Option<&str>) -> Option<u32> {
    arg.and_then(|a| a.parse().ok())
}

fn policy(cpu_seconds: u32, readable: Option<&str>) -> SandboxPolicy {
    SandboxPolicy {
        cpu_seconds,
        address_space_mib: 4096,
        parent_pid: None,
        readable_files: readable.map(PathBuf::from).into_iter().collect(),
    }
}

fn echo() -> std::io::Result<()> {
    let mut input = Vec::new();
    std::io::stdin().lock().read_to_end(&mut input)?;
    input.make_ascii_uppercase();
    let worker = std::thread::spawn(move || input);
    let output = worker
        .join()
        .map_err(|_| std::io::Error::other("worker panicked"))?;
    std::io::stdout().lock().write_all(&output)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let mode = args.get(1).map_or("echo", String::as_str);
    let path = args.get(2).map(String::as_str);
    match mode {
        "echo" => run(apply(&policy(30, None)), echo),
        "socket" => run(apply(&policy(30, None)), || {
            std::net::TcpStream::connect("127.0.0.1:9").map(drop)
        }),
        "open" => run(apply(&policy(30, None)), || {
            std::fs::File::open("/etc/hostname").map(drop)
        }),
        "cpu" => {
            if apply(&policy(1, None)).is_err() {
                return ExitCode::from(2);
            }
            let mut x = 1u64;
            loop {
                x = std::hint::black_box(x.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1));
            }
        }
        "landlock" => {
            // Filesystem restriction alone, to see the Landlock verdict (seccomp would kill first).
            let steps = process_hardening(None)
                .and(limits(&policy(30, path)))
                .and(landlock(&policy(30, path).readable_files));
            if steps.is_err() {
                return ExitCode::from(2);
            }
            let denied = std::fs::File::open("/etc/hostname")
                .is_err_and(|e| e.kind() == std::io::ErrorKind::PermissionDenied);
            let allowed = path.is_none_or(|p| std::fs::File::open(p).is_ok());
            if denied && allowed {
                ExitCode::SUCCESS
            } else {
                ExitCode::from(1)
            }
        }
        "abort" => run(apply(&policy(30, None)), || -> std::io::Result<()> {
            std::process::abort()
        }),
        "exec-map" | "exec-protect" | "sendto-addr" => {
            run(apply(&policy(30, None)), || misuse(mode))
        }
        "hold" => {
            // Hardens itself, then waits for the parent to close the channel: if the parent
            // thread's exit sent PDEATHSIG, the status shows SIGTERM instead of a clean exit.
            if process_hardening(parent_pid(path)).is_err() {
                return ExitCode::from(2);
            }
            let mut sink = Vec::new();
            let _ = std::io::stdin().lock().read_to_end(&mut sink);
            ExitCode::SUCCESS
        }
        "linger" => linger(args.get(3).and_then(|a| a.parse().ok())),
        "spawn-and-exit" => spawn_and_exit(),
        "ppid" => {
            // `path` carries the expected parent pid; the check refuses a mismatch.
            if process_hardening(parent_pid(path)).is_ok() {
                ExitCode::SUCCESS
            } else {
                ExitCode::from(1)
            }
        }
        "fork" => {
            if apply(&policy(30, None)).is_err() {
                return ExitCode::from(2);
            }
            // SAFETY: the probe is single-threaded and the child only calls `_exit`.
            let pid = unsafe { libc::fork() };
            if pid == 0 {
                // SAFETY: `_exit` is async-signal-safe and never returns.
                unsafe { libc::_exit(0) }
            }
            // Reaching this line means the filter let `fork` through.
            ExitCode::from(1)
        }
        "stray-fd" => {
            let _stray = std::fs::File::open("/etc/hostname");
            match apply(&policy(30, None)) {
                Err(SandboxError::UnexpectedDescriptor(_)) => ExitCode::SUCCESS,
                _ => ExitCode::from(1),
            }
        }
        _ => ExitCode::from(2),
    }
}

fn run<T>(
    applied: Result<(), SandboxError>,
    action: impl FnOnce() -> std::io::Result<T>,
) -> ExitCode {
    if applied.is_err() {
        return ExitCode::from(2);
    }
    match action() {
        Ok(_) => ExitCode::SUCCESS,
        Err(_) => ExitCode::from(1),
    }
}

/// Calls that the filter restricts by argument; each must die of the filter, not return.
fn misuse(mode: &str) -> std::io::Result<()> {
    const PAGE: usize = 4096;
    // SAFETY: a plain mmap with valid arguments, made to see whether the filter lets it through;
    // the memory it maps is never touched.
    let map = |prot: i32| unsafe {
        libc::mmap(
            std::ptr::null_mut(),
            PAGE,
            prot,
            libc::MAP_PRIVATE | libc::MAP_ANONYMOUS,
            -1,
            0,
        )
    };
    match mode {
        "exec-map" => {
            map(libc::PROT_READ | libc::PROT_EXEC);
        }
        "exec-protect" => {
            let page = map(libc::PROT_READ | libc::PROT_WRITE);
            // SAFETY: mprotect on the page just mapped; the page is never touched.
            unsafe { libc::mprotect(page, PAGE, libc::PROT_READ | libc::PROT_EXEC) };
        }
        _ => {
            let addr = libc::sockaddr_in {
                sin_family: 2,
                sin_port: 0,
                sin_addr: libc::in_addr { s_addr: 0 },
                sin_zero: [0; 8],
            };
            let size = u32::try_from(std::mem::size_of::<libc::sockaddr_in>()).unwrap_or(0);
            // SAFETY: sendto with a valid buffer and a valid sockaddr_in; the filter decides first.
            unsafe {
                libc::sendto(
                    1,
                    b"x".as_ptr().cast(),
                    1,
                    0,
                    std::ptr::from_ref(&addr).cast(),
                    size,
                )
            };
        }
    }
    Ok(())
}

/// Hardens itself and then ignores its channel: only the parent-death signal (or this bound,
/// which keeps a failing test from leaving a child behind) ends it.
fn linger(parent: Option<u32>) -> ExitCode {
    if process_hardening(parent).is_err() {
        return ExitCode::from(2);
    }
    // Ready: the parent waits for this byte, so the signal is armed before it ends.
    let _ = std::io::stdout().write_all(b"r");
    let _ = std::io::stdout().flush();
    std::thread::sleep(std::time::Duration::from_secs(20));
    ExitCode::SUCCESS
}

/// The parent side of the parent-death test: starts a `linger` child from this (the main)
/// thread, waits until it is armed, reports its pid and ends at once.
fn spawn_and_exit() -> ExitCode {
    let Ok(runtime) = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    else {
        return ExitCode::from(2);
    };
    let _entered = runtime.enter();
    let command = ChildCommand {
        program: std::env::current_exe().unwrap_or_default(),
        args: vec!["linger".into()],
    };
    let Ok(mut spawned) = spawn(&command) else {
        return ExitCode::from(1);
    };
    let mut ready = [0u8; 1];
    if runtime
        .block_on(spawned.channel.read_exact(&mut ready))
        .is_err()
    {
        return ExitCode::from(1);
    }
    let pid = spawned.child.id().unwrap_or(0);
    let _ = writeln!(std::io::stdout(), "{pid}");
    ExitCode::SUCCESS
}
