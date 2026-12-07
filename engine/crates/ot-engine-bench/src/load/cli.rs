//! `ot-engine-bench load plan|run`.
//!
//! Exit codes: 0 done, 1 the run finished with failed jobs or sessions (the report is still
//! written), 2 bad input or an engine that could not be reached.

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use clap::{Args, Subcommand};
use serde_json::{Value, json};

use super::arrivals::{self, Order};
use super::grpc::GrpcTarget;
use super::mix::{Arrival, LoadMix};
use super::run::{self, LiveEndpoint, RunOptions};
use crate::mint_args::MintArgs;

/// `load <command>`.
#[derive(Debug, Subcommand)]
pub enum LoadCommand {
    /// Print the seeded schedule of a mix without playing it.
    Plan(PlanArgs),
    /// Play a mix against a running engine for a window and write the report.
    Run(Box<RunArgs>),
}

/// Arguments of `load plan`.
#[derive(Debug, Args)]
pub struct PlanArgs {
    /// The `ot-load-mix/v1` file.
    #[arg(long)]
    mix: PathBuf,
    /// Length of the window, seconds (a Poisson schedule lasts this long).
    #[arg(long, default_value_t = 60)]
    seconds: u64,
    /// Closed-loop jobs shown per client.
    #[arg(long, default_value_t = 8)]
    preview: u64,
}

/// Arguments of `load run`.
#[derive(Debug, Args)]
pub struct RunArgs {
    /// The `ot-load-mix/v1` file.
    #[arg(long)]
    mix: PathBuf,
    /// Length of the load window, seconds.
    #[arg(long, default_value_t = 60)]
    seconds: u64,
    /// How long in-flight batch jobs get after the window before they are cancelled, seconds.
    #[arg(long, default_value_t = 120)]
    grace_s: u64,
    /// Live frame length, milliseconds.
    #[arg(long, default_value_t = 40)]
    frame_ms: u32,
    /// The engine's gRPC address (`host:port`), for the batch side.
    #[arg(long)]
    grpc: Option<String>,
    /// The file holding the engine's internal secret, for the batch side.
    #[arg(long)]
    secret_file: Option<PathBuf>,
    #[command(flatten)]
    mint: MintArgs,
    /// Where the `ot-load-report/v1` JSON goes.
    #[arg(long)]
    out: PathBuf,
}

fn fail(message: &str) -> ExitCode {
    eprintln!("ot-engine-bench load: {message}");
    ExitCode::from(2)
}

/// Runs a `load` command.
pub fn run(cmd: &LoadCommand) -> ExitCode {
    let result = match cmd {
        LoadCommand::Plan(args) => plan(args),
        LoadCommand::Run(args) => runtime().and_then(|rt| rt.block_on(play(args))),
    };
    result.unwrap_or_else(|message| fail(&message))
}

fn runtime() -> Result<tokio::runtime::Runtime, String> {
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .map_err(|e| format!("cannot start the runtime: {e}"))
}

fn base_of(mix: &Path) -> PathBuf {
    mix.parent().map_or_else(PathBuf::new, Path::to_path_buf)
}

fn plan(args: &PlanArgs) -> Result<ExitCode, String> {
    let mix = LoadMix::from_file(&args.mix).map_err(|e| e.to_string())?;
    let corpora = run::recordings(&mix, &base_of(&args.mix))?;
    let batch_json = match &mix.batch {
        Some(spec) => {
            let order = Order::new(mix.seed, &corpora.batch).ok_or("no batch recordings")?;
            let jobs: Value = match &spec.arrival {
                Arrival::ClosedLoop { clients } => json!(arrivals::closed_loop_preview(
                    &order,
                    *clients,
                    args.preview
                )),
                Arrival::Poisson { rate_per_s } => json!(arrivals::poisson(
                    mix.seed,
                    &order,
                    *rate_per_s,
                    args.seconds as f64
                )),
            };
            json!({"arrival": spec.arrival, "recordings": order.len(), "jobs": jobs})
        }
        None => Value::Null,
    };
    let live_json = if mix.live.is_empty() {
        Value::Null
    } else {
        json!(run::live_plan(&mix, &corpora.live)?)
    };
    let doc = json!({"mix": mix.name, "seed": mix.seed, "batch": batch_json,
        "live": live_json, "skipped_corpora": corpora.skipped});
    println!(
        "{}",
        serde_json::to_string_pretty(&doc).map_err(|e| e.to_string())?
    );
    Ok(ExitCode::SUCCESS)
}

async fn play(args: &RunArgs) -> Result<ExitCode, String> {
    let mix = LoadMix::from_file(&args.mix).map_err(|e| e.to_string())?;
    let target = match (&mix.batch, &args.grpc, &args.secret_file) {
        (Some(spec), Some(addr), Some(file)) => {
            let secret = std::fs::read_to_string(file)
                .map_err(|e| format!("--secret-file {}: {e}", file.display()))?;
            Some(GrpcTarget::connect(addr, &secret, spec).await?)
        }
        (Some(_), _, _) => return Err("a batch mix needs --grpc and --secret-file".into()),
        (None, _, _) => None,
    };
    let live = if mix.live.is_empty() {
        None
    } else {
        Some(LiveEndpoint {
            minter: args.mint.minter()?,
        })
    };
    let opts = RunOptions {
        window: Duration::from_secs(args.seconds),
        grace: Duration::from_secs(args.grace_s),
        frame_ms: args.frame_ms,
    };
    let report = run::run(
        &mix,
        &base_of(&args.mix),
        target.as_ref(),
        live.as_ref(),
        opts,
    )
    .await?;
    let text = serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?;
    std::fs::write(&args.out, format!("{text}\n"))
        .map_err(|e| format!("{}: {e}", args.out.display()))?;
    let failed = report.batch.as_ref().is_some_and(|b| b.failed > 0)
        || report
            .live
            .as_ref()
            .is_some_and(|l| !l.failed_sessions.is_empty());
    println!("{text}");
    Ok(if failed {
        ExitCode::from(1)
    } else {
        ExitCode::SUCCESS
    })
}
