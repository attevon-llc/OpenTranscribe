//! Started in the sandbox by the tests, then tries one thing. The test reads how it ended.
//!
//! `sandbox-probe <mode> [arg]`. Exit 0: the action succeeded; exit 1: it failed with an error;
//! a kernel kill (the filter's SIGSYS, the CPU limit's SIGXCPU) shows as the signal.

use std::io::{Read as _, Write as _};
use std::process::ExitCode;

fn outcome<T>(result: std::io::Result<T>) -> ExitCode {
    match result {
        Ok(_) => ExitCode::SUCCESS,
        Err(_) => ExitCode::from(1),
    }
}

fn echo() -> std::io::Result<()> {
    let mut input = Vec::new();
    std::io::stdin().lock().read_to_end(&mut input)?;
    input.make_ascii_uppercase();
    // A thread, as ffmpeg starts them: `clone` with CLONE_THREAD stays allowed.
    let worker = std::thread::spawn(move || input);
    let output = worker
        .join()
        .map_err(|_| std::io::Error::other("worker panicked"))?;
    std::io::stdout().lock().write_all(&output)
}

#[expect(unsafe_code, reason = "raw syscalls the filter is meant to refuse")]
fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let mode = args.get(1).map_or("echo", String::as_str);
    let arg = args.get(2).map(String::as_str);
    match mode {
        "echo" => outcome(echo()),
        "socket" => outcome(std::net::TcpStream::connect("127.0.0.1:9")),
        "unix-socket" => outcome(std::os::unix::net::UnixStream::connect("/run/x.sock")),
        "unix-bind-abstract" => {
            use std::os::linux::net::SocketAddrExt as _;
            outcome(
                std::os::unix::net::SocketAddr::from_abstract_name(b"ot-probe")
                    .and_then(|a| std::os::unix::net::UnixDatagram::bind_addr(&a)),
            )
        }
        "read" => outcome(std::fs::read(arg.unwrap_or("/etc/hostname"))),
        "write" => outcome(std::fs::write(arg.unwrap_or("/tmp/ot-probe"), b"x")),
        "fork" => {
            // SAFETY: the child only calls `_exit`.
            let pid = unsafe { libc::fork() };
            if pid == 0 {
                // SAFETY: `_exit` is async-signal-safe and never returns.
                unsafe { libc::_exit(0) }
            }
            ExitCode::from(if pid < 0 { 1 } else { 0 })
        }
        "signal-parent" => {
            // SAFETY: signal 0 only checks that the target exists; the filter decides first.
            let rc = unsafe { libc::kill(libc::getppid(), 0) };
            ExitCode::from(u8::from(rc != 0))
        }
        "cpu" => {
            let mut x = 1u64;
            loop {
                x = std::hint::black_box(x.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1));
            }
        }
        "abort" => std::process::abort(),
        "env" => {
            let _ = writeln!(std::io::stdout(), "{}", std::env::vars().count());
            ExitCode::SUCCESS
        }
        "hold" => {
            // Waits for EOF on stdin.
            let mut sink = Vec::new();
            let _ = std::io::stdin().lock().read_to_end(&mut sink);
            ExitCode::SUCCESS
        }
        "ignore-term" => {
            // SAFETY: SIG_IGN for SIGTERM; nothing else changes.
            unsafe { libc::signal(libc::SIGTERM, libc::SIG_IGN) };
            let _ = std::io::stdout().write_all(b"r");
            let _ = std::io::stdout().flush();
            std::thread::sleep(std::time::Duration::from_secs(30));
            ExitCode::SUCCESS
        }
        _ => ExitCode::from(2),
    }
}
