//! `ot-nn-bench`: the measurement binary of `ot-nn` (full-pipeline plan section 3.2: the caller
//! of every `nn` kernel until the model lanes land).
//!
//! `kernels` runs the kernel leg (E-1) on one GPU and writes a JSON report; the coordinator runs
//! it, lanes never do. It refuses to start unless `CUDA_VISIBLE_DEVICES` names allowed cards only
//! (never GPU 0; plan section 1, rule 4) and uses ordinal 0 of the visible set:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//!     cargo run -p ot-nn --features kernels --bin ot-nn-bench -- kernels --all --report kernels.json

#![forbid(unsafe_code)]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::leg::{self, Area, LegTolerances};
use ot_whisper::kernels::leg::{LegError, LegRow};
use serde_json::json;

/// Measurement legs of the shared encoder kernels
#[derive(Debug, Parser)]
#[command(name = "ot-nn-bench", version, about)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Kernel parity on the GPU: every case against its host reference, judged with the
    /// committed tolerances (set CUDA_DEVICE_ORDER=PCI_BUS_ID and CUDA_VISIBLE_DEVICES to an
    /// allowed card, never 0)
    Kernels {
        /// Run every area (the default when no --area is given)
        #[arg(long)]
        all: bool,
        /// Run only these areas; repeat for several
        #[arg(long = "area", value_enum)]
        areas: Vec<AreaArg>,
        /// Where to write the JSON report
        #[arg(long)]
        report: PathBuf,
    },
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum AreaArg {
    Shared,
    Nembed,
    Nattn,
    Nconv,
    Npool,
    Nhead,
}

impl From<AreaArg> for Area {
    fn from(arg: AreaArg) -> Self {
        match arg {
            AreaArg::Shared => Self::Shared,
            AreaArg::Nembed => Self::Embed,
            AreaArg::Nattn => Self::Attn,
            AreaArg::Nconv => Self::Conv,
            AreaArg::Npool => Self::Pool,
            AreaArg::Nhead => Self::Head,
        }
    }
}

#[derive(Debug, thiserror::Error)]
enum BenchError {
    #[error(transparent)]
    Leg(#[from] LegError),
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
    #[error("refused: CUDA_VISIBLE_DEVICES={0:?} must name allowed cards only, never GPU 0")]
    Device(String),
    #[error("{0}: {1}")]
    Write(PathBuf, String),
}

/// The visible cards, refusing an unset list or one that names GPU 0.
fn check_devices() -> Result<(), BenchError> {
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    let refused = visible.trim().is_empty()
        || visible
            .split(',')
            .map(str::trim)
            .any(|card| card == "0" || card.parse::<u32>().is_err());
    if refused {
        return Err(BenchError::Device(visible));
    }
    Ok(())
}

fn row_json(row: &LegRow) -> serde_json::Value {
    let a = &row.agreement;
    json!({
        "kernel": row.kernel,
        "case": row.case,
        "n": a.n,
        "max_ulp": a.max_ulp,
        "max_scaled_excess": a.max_scaled_excess,
        "differing": a.differing,
        "rel_l2": a.rel_l2,
        "max_abs": a.max_abs,
        "ok": row.verdict.is_ok(),
        "failures": row.verdict.failures,
    })
}

/// Runs the leg; `Ok(false)` when a row is outside its tolerance.
fn kernels(areas: Vec<Area>, report: PathBuf) -> Result<bool, BenchError> {
    check_devices()?;
    let runtime = NnRuntime::open(0, cudakit::Options::default())?;
    let tolerances = LegTolerances::committed()?;
    let rows = leg::run_areas(&runtime, &tolerances, &areas)?;
    let failed = rows.iter().filter(|row| !row.verdict.is_ok()).count();
    for row in &rows {
        println!(
            "{:<26} {}  [{}]",
            row.kernel,
            if row.verdict.is_ok() {
                "ok    "
            } else {
                "FAILED"
            },
            row.case
        );
    }
    let document = json!({
        "schema": "ot-nn-kernel-leg/v1",
        "device": runtime.compute_capability().to_string(),
        "rows": rows.iter().map(row_json).collect::<Vec<_>>(),
        "failed": failed,
    });
    let text = serde_json::to_string_pretty(&document)
        .map_err(|error| BenchError::Write(report.clone(), error.to_string()))?;
    std::fs::write(&report, text + "\n")
        .map_err(|error| BenchError::Write(report.clone(), error.to_string()))?;
    println!(
        "{} rows, {failed} outside tolerance; report {}",
        rows.len(),
        report.display()
    );
    Ok(failed == 0)
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let result = match cli.command {
        Command::Kernels { all, areas, report } => {
            let areas: Vec<Area> = if all || areas.is_empty() {
                Area::ALL.to_vec()
            } else {
                areas.into_iter().map(Area::from).collect()
            };
            kernels(areas, report)
        }
    };
    match result {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::from(1),
        Err(error) => {
            eprintln!("ot-nn-bench: {error}");
            ExitCode::from(2)
        }
    }
}
