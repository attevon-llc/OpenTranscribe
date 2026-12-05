//! `cargo xtask <task>`: repository chores for the engine workspace.
//!
//! Each lane adds its own task (licences, proto generation, kernel checks, the upstream pin
//! checker) as a module; this entry point only dispatches.

#![forbid(unsafe_code)]

use std::process::ExitCode;

const USAGE: &str = "usage: cargo xtask <task>\n\ntasks:\n  (none yet)";

fn main() -> ExitCode {
    let task = std::env::args().nth(1);
    match task.as_deref() {
        Some("-h" | "--help") => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}
