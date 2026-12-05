//! The `ot-engine` binary. L1-C replaces this entry point with the service wiring and the rest
//! of the CLI (`serve`, `healthcheck`); until then it reports its version and runs `config`.

#![forbid(unsafe_code)]

mod config_cli;

use std::process::ExitCode;

use clap::{Parser, Subcommand};

#[derive(Debug, Parser)]
#[command(name = "ot-engine", version)]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Check and print the engine configuration.
    #[command(subcommand)]
    Config(config_cli::ConfigCommand),
}

fn main() -> ExitCode {
    match Cli::parse().command {
        Some(Command::Config(cmd)) => {
            config_cli::run(&cmd, &mut std::io::stdout(), &mut std::io::stderr())
        }
        None => {
            println!("ot-engine {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
    }
}
