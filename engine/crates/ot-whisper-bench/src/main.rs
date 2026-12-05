//! `ot-whisper-bench`: the measurement binary of `ot-whisper` (WN plan section 3.4).
//!
//! The coordinator runs it in kernel and pipeline legs; lanes never run it on a GPU. Legs are
//! added as subcommands by the lanes that own them. The subcommands here need no GPU.

#![forbid(unsafe_code)]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand};
use ot_whisper::parity::{ParityError, ToleranceFile};

/// Measurement legs of the native Whisper runtime
#[derive(Debug, Parser)]
#[command(name = "ot-whisper-bench", version, about)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Validate a kernel tolerance file: classes, kernel entries and reasons for loosening
    Tolerances {
        /// Path of `kernel_tolerances.toml`
        file: PathBuf,
    },
}

fn run(cli: Cli) -> Result<(), ParityError> {
    match cli.command {
        Command::Tolerances { file } => {
            let tolerances = ToleranceFile::load(&file)?;
            println!("ok; kernels: {}", tolerances.kernel_names().count());
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    match run(Cli::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("error: {error}");
            ExitCode::from(1)
        }
    }
}
