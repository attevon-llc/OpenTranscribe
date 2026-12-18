//! `ot-live-sim`: simulated live streams against `/v1/live`.
//!
//! - `plan --print`: the deterministic plan for a seed, as JSON.
//! - `run`: plays a plan in real time and writes the `ot-live-run/v1` log the scorer reads.
//!
//! Exit codes: 0 done, 1 a session failed, 2 bad input.

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Args, Parser, Subcommand};
use ot_engine_bench::client::RunClock;
use ot_engine_bench::mint_args::MintArgs;
use ot_engine_bench::schedule::{Plan, load_meetings};
use ot_engine_bench::sim::{Options, RunLog, play_plan};

#[derive(Debug, Parser)]
#[command(
    version,
    about = "Simulated /v1/live streams for load and latency measurement"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Print the plan for a seed (deterministic), or just the plan, without running it.
    Plan(PlanArgs),
    /// Play a plan in real time and write the run log.
    Run(Box<RunArgs>),
}

#[derive(Debug, Args)]
struct PlanArgs {
    /// Corpus manifest (`docs/results/benchmark-corpus/parity_ami_test16.json`).
    #[arg(
        long,
        default_value = "docs/results/benchmark-corpus/parity_ami_test16.json"
    )]
    corpus: PathBuf,
    /// Directory the manifest's `filename`s are under (`/mnt/nas/datasets/speech`).
    #[arg(long, default_value = "/mnt/nas/datasets/speech")]
    audio_root: PathBuf,
    /// Seed.
    #[arg(long, default_value_t = 1)]
    seed: u64,
    /// Number of sessions (32 = every meeting twice).
    #[arg(long, default_value_t = 32)]
    sessions: usize,
    /// Connects are spread over this many seconds.
    #[arg(long, default_value_t = 60.0)]
    stagger_s: f64,
    /// Engines to request, cycled.
    #[arg(long, value_delimiter = ',', default_value = "auto")]
    engines: Vec<String>,
    /// Print the plan as JSON (the only output; kept so a script says what it means).
    #[arg(long)]
    print: bool,
}

#[derive(Debug, Args)]
struct RunArgs {
    #[command(flatten)]
    plan: PlanArgs,
    #[command(flatten)]
    mint: MintArgs,
    /// Frame length, milliseconds.
    #[arg(long, default_value_t = 40)]
    frame_ms: u32,
    /// Play only this many seconds of each session (smoke runs).
    #[arg(long)]
    max_seconds: Option<f64>,
    /// The run log.
    #[arg(long)]
    out: PathBuf,
}

fn plan_of(args: &PlanArgs) -> Result<Plan, String> {
    let meetings = load_meetings(&args.corpus, &args.audio_root)?;
    let engines: Vec<&str> = args.engines.iter().map(String::as_str).collect();
    Plan::from_seed(
        args.seed,
        &meetings,
        args.sessions,
        args.stagger_s,
        &engines,
    )
    .map_err(|e| e.to_string())
}

#[tokio::main]
async fn main() -> ExitCode {
    let result = match Cli::parse().command {
        Command::Plan(args) => plan_of(&args).and_then(|plan| {
            serde_json::to_string_pretty(&plan)
                .map(|json| println!("{json}"))
                .map_err(|e| e.to_string())
        }),
        Command::Run(args) => run(&args).await,
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("ot-live-sim: {message}");
            ExitCode::from(2)
        }
    }
}

async fn run(args: &RunArgs) -> Result<(), String> {
    let plan = plan_of(&args.plan)?;
    let minter = args.mint.minter()?;
    let clock = RunClock::now();
    let log = RunLog::create(&args.out, &plan, clock)?;
    let opts = Options {
        frame_ms: args.frame_ms,
        max_seconds: args.max_seconds,
    };
    play_plan(plan, &minter, opts, clock, vec![Box::new(log)])
        .await
        .map_err(|e| e.to_string())
}
