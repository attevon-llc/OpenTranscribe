//! Test helper: starts `sleep <seconds>` (guarded, or not with `unguarded`), prints the child's
//! pid and exits at once, so the test can watch what happens to the child of a dead parent.
//! Usage: `orphan-parent guarded|unguarded <seconds>`.

use std::process::{Command, ExitCode, Stdio};

use spike_demux::supervise::guard;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let (Some(mode), Some(seconds)) = (args.get(1), args.get(2)) else {
        return ExitCode::from(2);
    };
    let mut command = Command::new("sleep");
    command
        .arg(seconds)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    if mode == "guarded" {
        guard(&mut command, 60);
    }
    match command.spawn() {
        Ok(child) => {
            println!("{}", child.id());
            ExitCode::SUCCESS
        }
        Err(_) => ExitCode::FAILURE,
    }
}
