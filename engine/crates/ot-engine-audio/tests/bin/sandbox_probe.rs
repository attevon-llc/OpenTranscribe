//! Applies the sandbox to itself, then tries something. The test reads how it ended.
//!
//! `sandbox_probe <mode> [path]`. Exit code 0 means the mode behaved as intended; a kernel kill
//! shows as the signal in the exit status.

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::ExitCode;

use ot_engine_audio::sandbox::{
    SandboxError, SandboxPolicy, apply, landlock, limits, process_hardening,
};

fn policy(cpu_seconds: u32, readable: Option<&str>) -> SandboxPolicy {
    SandboxPolicy {
        cpu_seconds,
        address_space_mib: 4096,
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
            let steps = process_hardening()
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
