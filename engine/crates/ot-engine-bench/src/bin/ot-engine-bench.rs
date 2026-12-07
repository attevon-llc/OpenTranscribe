//! `ot-engine-bench`: tools that drive the engine's configuration and load.
//!
//! - `tune`: search the batching knobs of a profile under a load mix and write a proposed
//!   profile and a tuning report.
//!
//! Exit codes: 0 done, 1 a run or a file failed, 2 bad input, 3 no configuration kept every
//! constraint.

use std::process::ExitCode;

use clap::{Parser, Subcommand};
use ot_engine_bench::tune::cli::{self, TuneArgs};

#[derive(Debug, Parser)]
#[command(version, about = "Engine profile tuning and load tools")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Search a profile's batching knobs under a load mix and propose a tuned profile.
    Tune(Box<TuneArgs>),
}

fn main() -> ExitCode {
    match Cli::parse().command {
        Command::Tune(args) => cli::run(
            &args,
            &mut std::io::stdout().lock(),
            &mut std::io::stderr().lock(),
        ),
    }
}
