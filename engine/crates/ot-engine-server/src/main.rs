//! The `ot-engine` binary: a thin CLI over `ot_engine_server` (`serve`, `healthcheck`,
//! `selftest`, `config`, `client`).

#![forbid(unsafe_code)]

mod client;
mod config_cli;
mod engine_cli;
mod licence_cli;
mod models_cli;
mod models_tune;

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
    /// Serve gRPC and HTTP until SIGTERM, then drain.
    Serve(engine_cli::ServeArgs),
    /// Exit 0 when the engine's own `/healthz` (or `/readyz`) answers 200.
    Healthcheck(engine_cli::HealthcheckArgs),
    /// Run the checks that need the container or a GPU.
    Selftest(engine_cli::SelftestArgs),
    /// Check and print the engine configuration.
    #[command(subcommand)]
    Config(config_cli::ConfigCommand),
    /// Provision the pinned model sets: pull, verify, lock, status.
    #[command(subcommand)]
    Models(models_cli::ModelsCommand),
    /// Measurement and smoke calls to a running engine, and GPU tools (feature `kernels`).
    #[command(subcommand)]
    Client(client::ClientCommand),
}

fn main() -> ExitCode {
    match Cli::parse().command {
        Some(Command::Serve(args)) => engine_cli::serve(&args),
        Some(Command::Healthcheck(args)) => engine_cli::healthcheck(&args),
        Some(Command::Selftest(args)) => engine_cli::selftest(&args),
        Some(Command::Config(cmd)) => {
            config_cli::run(&cmd, &mut std::io::stdout(), &mut std::io::stderr())
        }
        Some(Command::Models(cmd)) => models_cli::run(&cmd, &mut std::io::stdout()),
        Some(Command::Client(cmd)) => client::run(&cmd),
        None => {
            println!("ot-engine {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
    }
}
