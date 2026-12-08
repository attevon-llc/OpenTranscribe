//! `ot-engine-bench`: tools that drive the engine's configuration and load.
//!
//! - `cell`: one engine start, one load mix, one measurement (what `tune` runs per candidate).
//! - `live-capacity`: find the most live sessions per engine the card keeps within the latency
//!   bounds under batch load, and write the slots.
//! - `load`: play a load mix against a running engine and write a latency report.
//! - `tune`: search the batching knobs of a profile under a load mix and write a proposed
//!   profile and a tuning report.
//!
//! Exit codes: 0 done, 1 a run or a file failed, 2 bad input, 3 no configuration kept every
//! constraint.

use std::process::ExitCode;

use clap::{Parser, Subcommand};
use ot_engine_bench::capacity::cli::{self as capacity_cli, CapacityArgs};
use ot_engine_bench::cell::cli::{CellArgs, run_cell};
use ot_engine_bench::load::cli::{self as load_cli, LoadCommand};
use ot_engine_bench::tune::cli::{self, TuneArgs};

#[derive(Debug, Parser)]
#[command(version, about = "Engine profile tuning and load tools")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Start an engine on a candidate configuration, play a mix, write one `ot-tune-cell/v1`.
    Cell(Box<CellArgs>),
    /// Find the most live sessions of each engine this card keeps within the bounds.
    LiveCapacity(Box<CapacityArgs>),
    /// Play a load mix (batch jobs over gRPC, live streams over WebSocket) against an engine.
    #[command(subcommand)]
    Load(LoadCommand),
    /// Search a profile's batching knobs under a load mix and propose a tuned profile.
    Tune(Box<TuneArgs>),
}

fn main() -> ExitCode {
    match Cli::parse().command {
        Command::Cell(args) => run_cell(&args),
        Command::LiveCapacity(args) => capacity_cli::run(
            &args,
            &mut std::io::stdout().lock(),
            &mut std::io::stderr().lock(),
        ),
        Command::Load(cmd) => load_cli::run(&cmd),
        Command::Tune(args) => cli::run(
            &args,
            &mut std::io::stdout().lock(),
            &mut std::io::stderr().lock(),
        ),
    }
}
