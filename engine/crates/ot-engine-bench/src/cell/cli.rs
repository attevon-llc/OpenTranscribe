//! `ot-engine-bench cell`: one cell run of the tuner (the contract of `tune::process`).
//!
//! ```text
//! ot-engine-bench cell --config engine.toml --mix mix.json --seconds 120 --out cell.json \
//!     --engine-bin ot-engine --vram nvml:1
//! ```
//!
//! It starts the engine with `--config` as its operator file, plays the mix through the load
//! generator, reads the engine's p95 histograms and the card's VRAM peak, stops the engine with
//! SIGTERM, and writes the `ot-tune-cell/v1` document. Exit 0 for every outcome the engine
//! produced (an out-of-memory one included); 1 when the harness broke (the engine would not start
//! or stop, a probe failed); 2 for bad input.
//!
//! If the runner itself gets SIGTERM it stops the load, stops the engine the same way and exits 1:
//! the tuner never leaves an engine, and its CUDA context, behind.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use clap::Args;
use ot_engine_config::{LoadInputs, MapEnv, load};
use tokio::signal::unix::{SignalKind, signal};

use super::detach::write_detached;
use super::engine::{EngineProc, connect_addr, count_oom_lines};
use super::measure::{Observed, measurement};
use super::vram::{FORBIDDEN_ENV, FileProbe, NvmlProbe, VramProbe, VramSampler, refuse_forbidden};
use crate::load::grpc::GrpcTarget;
use crate::load::mix::LoadMix;
use crate::load::run::{LiveEndpoint, RunOptions, run};
use crate::load::summary::LoadReport;
use crate::mint_args::{MintArgs, MintMode};

/// Arguments of `cell`.
#[derive(Debug, Args)]
pub struct CellArgs {
    /// The candidate's whole effective configuration; the engine's operator file.
    #[arg(long)]
    config: PathBuf,
    /// The `ot-load-mix/v1` file to play.
    #[arg(long)]
    mix: PathBuf,
    /// Length of the load window, seconds.
    #[arg(long)]
    seconds: u64,
    /// Where the `ot-tune-cell/v1` measurement goes.
    #[arg(long)]
    out: PathBuf,
    /// The engine binary; it is run as `<bin> serve --operator-file <config> [--engine-arg..]`.
    #[arg(long, default_value = "ot-engine")]
    engine_bin: PathBuf,
    /// An extra argument for the engine; repeatable.
    #[arg(long = "engine-arg", allow_hyphen_values = true)]
    engine_args: Vec<OsString>,
    /// The card whose memory is sampled: `nvml:<index>` (NVML's PCI order; start the engine with
    /// `CUDA_DEVICE_ORDER=PCI_BUS_ID` so both mean the same card) or `file:<path>` holding a
    /// decimal byte count that something else keeps current. Cards in OT_FORBIDDEN_GPUS
    /// (default `0`) are refused.
    #[arg(long)]
    vram: String,
    /// Milliseconds between VRAM readings.
    #[arg(long, default_value_t = 100)]
    vram_sample_ms: u64,
    /// How long the engine may take to become ready, seconds.
    #[arg(long, default_value_t = 600)]
    ready_timeout_s: u64,
    /// How long in-flight batch jobs get after the window, seconds.
    #[arg(long, default_value_t = 120)]
    grace_s: u64,
    /// Live frame length, milliseconds.
    #[arg(long, default_value_t = 40)]
    frame_ms: u32,
    /// The engine's internal secret file; default: `auth.internal_secret_file` of the config.
    #[arg(long)]
    secret_file: Option<PathBuf>,
    /// Where the engine's gRPC listens; default: `server.grpc_bind` of the config.
    #[arg(long)]
    grpc: Option<String>,
    #[command(flatten)]
    mint: MintArgs,
}

/// Why a cell could not be measured, with the exit code it maps to.
enum Failure {
    Input(String),
    Harness(String),
}

fn input<E: std::fmt::Display>(what: &str) -> impl FnOnce(E) -> Failure + '_ {
    move |e| Failure::Input(format!("{what}: {e}"))
}

/// Runs `cell`.
pub fn run_cell(args: &CellArgs) -> ExitCode {
    let rt = match tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
    {
        Ok(rt) => rt,
        Err(e) => {
            eprintln!("ot-engine-bench cell: cannot start the runtime: {e}");
            return ExitCode::from(1);
        }
    };
    match rt.block_on(cell(args)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Failure::Input(m)) => {
            eprintln!("ot-engine-bench cell: {m}");
            ExitCode::from(2)
        }
        Err(Failure::Harness(m)) => {
            eprintln!("ot-engine-bench cell: {m}");
            ExitCode::from(1)
        }
    }
}

fn probe(spec: &str) -> Result<Box<dyn VramProbe>, Failure> {
    match spec.split_once(':') {
        Some(("nvml", index)) => {
            let index: u32 = index
                .parse()
                .map_err(|_| Failure::Input(format!("--vram: `{index}` is not a card index")))?;
            refuse_forbidden(index, std::env::var(FORBIDDEN_ENV).ok().as_deref())
                .map_err(Failure::Input)?;
            Ok(Box::new(NvmlProbe::open(index).map_err(Failure::Harness)?))
        }
        Some(("file", path)) => Ok(Box::new(FileProbe::new(PathBuf::from(path)))),
        _ => Err(Failure::Input(format!(
            "--vram `{spec}` is neither nvml:<index> nor file:<path>"
        ))),
    }
}

async fn cell(args: &CellArgs) -> Result<(), Failure> {
    let mix = LoadMix::from_file(&args.mix).map_err(input("mix"))?;
    let loaded = load(&LoadInputs {
        operator_file: Some(&args.config),
        env: &MapEnv(std::collections::BTreeMap::new()),
        gpu: None,
    })
    .map_err(input("configuration"))?;
    let server = &loaded.config.server;
    let http = connect_addr(&server.http_bind);
    let grpc = args
        .grpc
        .clone()
        .unwrap_or_else(|| connect_addr(&server.grpc_bind));
    let secret_file = args
        .secret_file
        .clone()
        .unwrap_or_else(|| PathBuf::from(&loaded.config.auth.internal_secret_file));
    let drain =
        Duration::from_secs(loaded.config.shutdown.drain_s) + Duration::from_secs(args.grace_s);
    let probe = probe(&args.vram)?;
    let mut mint = args.mint.clone();
    mint.default_ws_url(&http);
    mint.default_engine_name(&loaded.config.live.engine_name);
    let live = if mix.live.is_empty() {
        None
    } else {
        Some(LiveEndpoint {
            minter: mint.minter().map_err(Failure::Input)?,
        })
    };

    // Locally minted tokens are unknown to the API; keep the engine from asking it about them.
    let operator_file = if live.is_some() && matches!(mint.mint, MintMode::Local) {
        let path = args.out.with_extension("local-mint.toml");
        write_detached(&loaded.config, &path)
            .map_err(|e| Failure::Harness(format!("{}: {e}", path.display())))?;
        path
    } else {
        args.config.clone()
    };

    let mut terminated =
        signal(SignalKind::terminate()).map_err(|e| Failure::Harness(e.to_string()))?;
    let mut engine = EngineProc::spawn(
        &args.engine_bin,
        &args.engine_args,
        &operator_file,
        &args.out.with_extension("engine.log"),
        http,
    )
    .map_err(|e| Failure::Harness(format!("starting {}: {e}", args.engine_bin.display())))?;
    let ctx = Context {
        args,
        mix: &mix,
        grpc: &grpc,
        secret_file: &secret_file,
        live: live.as_ref(),
    };
    let played = tokio::select! {
        r = play(&ctx, &mut engine, probe) => r,
        _ = terminated.recv() => Err(Failure::Harness("the runner was asked to stop (SIGTERM)".into())),
    };
    let stopped = engine.stop(drain).await.map_err(Failure::Harness);
    let (report, scrapes, vram, oom) = played?;
    keep_scrapes(&args.out, &scrapes).map_err(Failure::Harness)?;
    let status = stopped?;
    if !status.success() {
        return Err(Failure::Harness(format!(
            "the engine exited with {status} after SIGTERM; log in {}",
            engine.log().display()
        )));
    }
    let m = measurement(&Observed {
        report: &report,
        before: &scrapes.0,
        after: &scrapes.1,
        vram_peak_bytes: vram,
        oom_lines: oom,
    })
    .map_err(Failure::Harness)?;
    write(&args.out, &m).map_err(Failure::Harness)
}

type Played = (
    LoadReport,
    (super::prom::Scrape, super::prom::Scrape),
    u64,
    u64,
);

/// What `play` needs besides the engine and the probe.
struct Context<'a> {
    args: &'a CellArgs,
    mix: &'a LoadMix,
    grpc: &'a str,
    secret_file: &'a Path,
    live: Option<&'a LiveEndpoint>,
}

async fn play(
    ctx: &Context<'_>,
    engine: &mut EngineProc,
    probe: Box<dyn VramProbe>,
) -> Result<Played, Failure> {
    let Context {
        args,
        mix,
        grpc,
        secret_file,
        live,
    } = *ctx;
    engine
        .wait_ready(Duration::from_secs(args.ready_timeout_s))
        .await
        .map_err(Failure::Harness)?;
    let target = match &mix.batch {
        Some(spec) => {
            let secret = std::fs::read_to_string(secret_file).map_err(|e| {
                Failure::Harness(format!("secret file {}: {e}", secret_file.display()))
            })?;
            Some(
                GrpcTarget::connect(grpc, &secret, spec)
                    .await
                    .map_err(Failure::Harness)?,
            )
        }
        None => None,
    };
    let oom_from = std::fs::metadata(engine.log()).map_or(0, |m| m.len());
    let before = engine.scrape().await.map_err(Failure::Harness)?;
    let sampler = VramSampler::start(probe, Duration::from_millis(args.vram_sample_ms))
        .map_err(Failure::Harness)?;
    let base = args
        .mix
        .parent()
        .map_or_else(PathBuf::new, Path::to_path_buf);
    let opts = RunOptions {
        window: Duration::from_secs(args.seconds),
        grace: Duration::from_secs(args.grace_s),
        frame_ms: args.frame_ms,
    };
    let report = run(mix, &base, target.as_ref(), live, opts)
        .await
        .map_err(Failure::Input);
    let after = engine.scrape().await.map_err(Failure::Harness);
    let peak = sampler.stop().map_err(Failure::Harness)?;
    let oom =
        count_oom_lines(engine.log(), oom_from).map_err(|e| Failure::Harness(e.to_string()))?;
    Ok((report?, (before, after?), peak.bytes, oom))
}

/// Writes the start and end scrape beside the measurement (`<out>.before.prom`,
/// `<out>.after.prom`): a cell whose numbers look wrong can then be read back.
fn keep_scrapes(
    out: &Path,
    (before, after): &(super::prom::Scrape, super::prom::Scrape),
) -> Result<(), String> {
    for (name, scrape) in [("before.prom", before), ("after.prom", after)] {
        let path = out.with_extension(name);
        std::fs::write(&path, scrape.text()).map_err(|e| format!("{}: {e}", path.display()))?;
    }
    Ok(())
}

fn write(path: &Path, m: &crate::tune::measure::Measurement) -> Result<(), String> {
    let text = serde_json::to_string_pretty(m).map_err(|e| e.to_string())?;
    let tmp = path.with_extension("json.part");
    std::fs::write(&tmp, format!("{text}\n")).map_err(|e| format!("{}: {e}", tmp.display()))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("{}: {e}", path.display()))
}
