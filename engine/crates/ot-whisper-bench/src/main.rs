//! `ot-whisper-bench`: the measurement binary of `ot-whisper` (WN plan section 3.4).
//!
//! The coordinator runs it in kernel and pipeline legs; lanes never run it on a GPU. Legs are
//! added as subcommands by the lanes that own them.

#![forbid(unsafe_code)]

use std::process::ExitCode;

fn main() -> ExitCode {
    eprintln!("ot-whisper-bench: no legs are implemented yet (WN plan section 3.4)");
    ExitCode::from(2)
}
