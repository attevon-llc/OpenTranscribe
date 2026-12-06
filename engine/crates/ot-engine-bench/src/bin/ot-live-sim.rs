//! `ot-live-sim`: simulated live streams against `/v1/live`.
//!
//! - `plan --print`: the deterministic plan for a seed, as JSON.
//! - `run`: plays a plan in real time and writes the `ot-live-run/v1` log the scorer reads.
//!
//! Exit codes: 0 done, 1 a session failed, 2 bad input.

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Args, Parser, Subcommand, ValueEnum};
use ot_engine_bench::client::{Audio, Config, RunClock, run_session};
use ot_engine_bench::mint;
use ot_engine_bench::report::{Line, Recorder, SCHEMA};
use ot_engine_bench::schedule::{Plan, SessionPlan, load_meetings};
use tokio::sync::mpsc;

/// The log queue: a slow disk slows the writer task, not the pacers (they `send` and a full
/// queue only delays the one task that is behind).
const LOG_QUEUE: usize = 8192;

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
    Run(RunArgs),
}

#[derive(Debug, Args)]
struct PlanArgs {
    /// Corpus manifest (`docs/benchmark-corpus/parity_ami_test16.json`).
    #[arg(long, default_value = "docs/benchmark-corpus/parity_ami_test16.json")]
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

#[derive(Debug, Clone, Copy, ValueEnum)]
enum Mint {
    /// A token signed with `--key` (an engine started with the matching public key).
    Local,
    /// A session opened through the application's API (`--api-url`, `--cookie`).
    Api,
}

#[derive(Debug, Args)]
struct RunArgs {
    #[command(flatten)]
    plan: PlanArgs,
    /// `ws://host:port/v1/live` of the engine (for `--mint local`; `api` takes it from the API).
    #[arg(long)]
    ws_url: Option<String>,
    /// How tokens are made.
    #[arg(long, value_enum, default_value = "local")]
    mint: Mint,
    /// Ed25519 PKCS#8 PEM private key for `--mint local`.
    #[arg(long)]
    key: Option<PathBuf>,
    /// Application URL for `--mint api`.
    #[arg(long)]
    api_url: Option<String>,
    /// A file holding the `Cookie` header value of a logged-in test user, for `--mint api` (a
    /// file, not an argument: an argument shows in `ps`).
    #[arg(long)]
    cookie_file: Option<PathBuf>,
    /// Language requested.
    #[arg(long, default_value = "en")]
    language: String,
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

/// How a session gets its URL and token.
#[derive(Clone)]
struct Minter {
    key: Option<ed25519_dalek::SigningKey>,
    ws_url: Option<String>,
    api_url: Option<String>,
    cookie: Option<String>,
    language: String,
}

impl Minter {
    fn from_args(args: &RunArgs) -> Result<Self, String> {
        let key = match (&args.mint, &args.key) {
            (Mint::Local, Some(path)) => Some(
                mint::signing_key_from_pem(
                    &std::fs::read_to_string(path)
                        .map_err(|e| format!("{}: {e}", path.display()))?,
                )
                .map_err(|e| e.to_string())?,
            ),
            (Mint::Local, None) => return Err("--mint local needs --key".into()),
            (Mint::Api, _) => None,
        };
        let cookie = args
            .cookie_file
            .as_ref()
            .map(|p| std::fs::read_to_string(p).map(|t| t.trim().to_owned()))
            .transpose()
            .map_err(|e| format!("--cookie-file: {e}"))?;
        Ok(Self {
            key,
            ws_url: args.ws_url.clone(),
            api_url: args.api_url.clone(),
            cookie,
            language: args.language.clone(),
        })
    }

    /// `(ws url, token)` for one session.
    async fn mint(&self, s: &SessionPlan) -> Result<(String, String), String> {
        if let Some(key) = &self.key {
            let url = self
                .ws_url
                .clone()
                .ok_or("--ws-url is required with --mint local")?;
            let sid = format!("sim-{}", s.index);
            let token = mint::mint_local(key, &sid, &s.engine, &self.language, mint::now_unix_s());
            return Ok((url, token));
        }
        let (api, cookie) = self
            .api_url
            .as_ref()
            .zip(self.cookie.as_ref())
            .ok_or("--mint api needs --api-url and --cookie-file")?;
        let made = mint::mint_api(api, cookie, &self.language, &s.engine)
            .await
            .map_err(|e| e.to_string())?;
        Ok((made.ws_url, made.token))
    }
}

/// Writes every line the sessions send to `out`, with the run header first and the end line last.
fn spawn_log_writer(
    out: &std::path::Path,
    plan: &Plan,
    clock: RunClock,
    mut rx: mpsc::Receiver<Line>,
) -> Result<tokio::task::JoinHandle<std::io::Result<()>>, String> {
    let file = std::fs::File::create(out).map_err(|e| format!("{}: {e}", out.display()))?;
    let plan_json = serde_json::to_value(plan).map_err(|e| e.to_string())?;
    Ok(tokio::task::spawn_blocking(move || {
        let mut rec = Recorder::new(std::io::BufWriter::new(file));
        let _ = rec.write(&Line::Run {
            schema: SCHEMA,
            started_unix_us: clock.started_unix_us,
            plan: plan_json,
        });
        while let Some(line) = rx.blocking_recv() {
            if rec.write(&line).is_err() {
                break;
            }
        }
        let _ = rec.write(&Line::End { us: clock.us() });
        rec.finish().map(|_| ())
    }))
}

async fn session(
    s: SessionPlan,
    minter: Minter,
    run: (RunClock, mpsc::Sender<Line>),
    frame_ms: u32,
    max_s: Option<f64>,
) -> Result<(), String> {
    tokio::time::sleep(std::time::Duration::from_secs_f64(s.start_delay_s)).await;
    let audio = Audio::from_wav(&s.audio, s.audio_offset_s, max_s).map_err(|e| e.to_string())?;
    let (ws_url, token) = minter.mint(&s).await?;
    let cfg = Config {
        session: s.index,
        ws_url,
        token,
        language: minter.language,
        engine: s.engine,
        frame_ms,
    };
    run_session(&cfg, &audio, run.0, run.1)
        .await
        .map(|_| ())
        .map_err(|e| format!("session {}: {e}", s.index))
}

async fn run(args: &RunArgs) -> Result<(), String> {
    let plan = plan_of(&args.plan)?;
    let minter = Minter::from_args(args)?;
    let clock = RunClock::now();
    let (tx, rx) = mpsc::channel::<Line>(LOG_QUEUE);
    let writer = spawn_log_writer(&args.out, &plan, clock, rx)?;
    let mut sessions = tokio::task::JoinSet::new();
    for s in plan.sessions {
        let task = session(
            s,
            minter.clone(),
            (clock, tx.clone()),
            args.frame_ms,
            args.max_seconds,
        );
        sessions.spawn(task);
    }
    drop(tx);
    let mut failed = Vec::new();
    while let Some(done) = sessions.join_next().await {
        match done {
            Ok(Ok(())) => {}
            Ok(Err(e)) => failed.push(e),
            Err(e) => failed.push(e.to_string()),
        }
    }
    writer
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?;
    if failed.is_empty() {
        Ok(())
    } else {
        Err(format!(
            "{} session(s) failed: {}",
            failed.len(),
            failed.join("; ")
        ))
    }
}
