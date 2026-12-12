//! `ot-nn-bench`: the measurement binary of `ot-nn` (the caller
//! of every `nn` kernel outside the model crates).
//!
//! `kernels` runs the kernel leg (E-1) on one GPU and writes a JSON report; it belongs to the GPU
//! test run. It refuses to start unless `CUDA_VISIBLE_DEVICES` names allowed cards only
//! (the forbidden card never) and uses ordinal 0 of the visible set:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//!     cargo run -p ot-nn --features kernels --bin ot-nn-bench -- kernels --all --report kernels.json
//!
//! `lstm` times one bidirectional LSTM layer (`ot_nn::kernels::lstm::BiLstm`) at a given shape,
//! by default gliner-pii-base's (input 768, hidden 384): the projection plan, the two
//! recurrences, and the whole layer, each the median wall time of synchronised calls.
//!
//! `lstm-head` times one launch of `nlstm_recurrence_head` (`ot_nn::kernels::lstm::HeadRecurrence`)
//! for one item, by default Silero VAD's width (128) over ES2004a's 32,793 windows: the GPU VAD
//! plan's probe P2 (`docs/design/v080_gpu_silero_vad_plan.md`, section 6):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//!     cargo run --release -p ot-nn --features kernels --bin ot-nn-bench -- lstm-head --steps 32793

#![forbid(unsafe_code)]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::leg::{self, Area, LegTolerances};
use ot_nn::kernels::lstm::{
    BiLstm, BiLstmInputs, BiLstmWeights, HeadRecurrence, HeadRun, HeadWeights,
};
use ot_nn::reference::lstm::{Direction, GATES, LstmShape, OwnedWeights, synthetic};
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
    /// Times one bidirectional LSTM layer (same device rules as `kernels`)
    Lstm {
        /// Items; each gets the full length unless --ragged
        #[arg(long, default_value_t = 1)]
        batch: usize,
        /// Padded steps (words)
        #[arg(long, default_value_t = 128)]
        steps: usize,
        /// Input width
        #[arg(long, default_value_t = 768)]
        input: usize,
        /// Hidden width per direction
        #[arg(long, default_value_t = 384)]
        hidden: usize,
        /// Give item i the length steps - i * steps / (2 * batch)
        #[arg(long)]
        ragged: bool,
        /// Timed calls per measurement, after three warm-up calls
        #[arg(long, default_value_t = 50)]
        iters: usize,
    },
    /// Times one speech-head recurrence launch of one item (same device rules as `kernels`)
    LstmHead {
        /// Steps (Silero windows of 32 ms); 32,793 is ES2004a
        #[arg(long, default_value_t = 32_793)]
        steps: usize,
        /// Hidden width
        #[arg(long, default_value_t = 128)]
        hidden: usize,
        /// Timed calls, after three warm-up calls
        #[arg(long, default_value_t = 10)]
        iters: usize,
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
    Nlstm,
    Nspan,
    Nf32,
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
            AreaArg::Nlstm => Self::Lstm,
            AreaArg::Nspan => Self::Span,
            AreaArg::Nf32 => Self::F32,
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

/// The median wall time of `iters` calls of `call`, each synchronised, after three warm-ups.
fn median_ms(
    runtime: &NnRuntime,
    iters: usize,
    mut call: impl FnMut() -> Result<(), cudakit::Error>,
) -> Result<f64, BenchError> {
    let mut times = Vec::with_capacity(iters);
    for i in 0..iters + 3 {
        let start = std::time::Instant::now();
        call()?;
        runtime
            .stream()
            .synchronize()
            .map_err(cudakit::Error::from)?;
        if i >= 3 {
            times.push(start.elapsed().as_secs_f64() * 1e3);
        }
    }
    times.sort_by(f64::total_cmp);
    Ok(times.get(times.len() / 2).copied().unwrap_or(f64::NAN))
}

/// Times one layer at `shape`; prints one JSON line.
fn lstm(shape: LstmShape, ragged: bool, iters: usize) -> Result<bool, BenchError> {
    check_devices()?;
    let runtime = NnRuntime::open(0, cudakit::Options::default())?;
    let stream = runtime.stream();
    let layer = BiLstm::load(&runtime)?;
    let weights = Direction::BOTH.map(|d| OwnedWeights::synthetic(shape.input, shape.hidden, 7, d));
    let device_weights = BiLstmWeights::upload(
        stream,
        shape.input,
        shape.hidden,
        [weights[0].view(), weights[1].view()],
    )?;
    let lens: Vec<u32> = (0..shape.batch)
        .map(|i| {
            let cut = if ragged {
                i * shape.steps / (2 * shape.batch)
            } else {
                0
            };
            u32::try_from(shape.steps - cut).unwrap_or(u32::MAX)
        })
        .collect();
    let rows = shape.batch * shape.steps;
    let x = ot_whisper::kernels::leg::fp16_values(rows * shape.input, 3, 1.0, 0.0);
    let x_dev = ot_whisper::kernels::leg::upload(stream, &x)?;
    let lens_dev = stream.clone_htod(&lens).map_err(cudakit::Error::from)?;
    let mut out = stream
        .alloc_zeros::<u16>(rows * 2 * shape.hidden)
        .map_err(cudakit::Error::from)?;
    let mut scratch = layer.scratch(&runtime, shape)?;
    let inputs = BiLstmInputs {
        weights: &device_weights,
        x: &x_dev.as_view(),
        lens: &lens_dev.as_view(),
    };
    let project = median_ms(&runtime, iters, || {
        layer.project(&runtime, inputs, &mut scratch)
    })?;
    let recur = median_ms(&runtime, iters, || {
        layer.recur(&runtime, inputs, &mut scratch, &mut out.as_view_mut())
    })?;
    let total = median_ms(&runtime, iters, || {
        layer.launch(&runtime, inputs, &mut scratch, &mut out.as_view_mut())
    })?;
    let schedule = *scratch.schedule();
    println!(
        "{}",
        json!({
            "device": runtime.compute_capability().to_string(),
            "batch": shape.batch, "steps": shape.steps, "input": shape.input,
            "hidden": shape.hidden, "lens": lens,
            "tile_rows": schedule.tile_rows, "tiles": schedule.tiles,
            "tiles_per_launch": schedule.tiles_per_launch,
            "concurrent": schedule.concurrent, "shared_bytes": schedule.shared_bytes,
            "projection_ms": project, "recurrence_ms": recur, "layer_ms": total,
            "recurrence_us_per_step": recur * 1e3 / shape.steps as f64,
            "iters": iters,
        })
    );
    Ok(true)
}

/// Times one speech-head launch of `steps` steps at `hidden`; prints one JSON line.
fn lstm_head(steps: usize, hidden: usize, iters: usize) -> Result<bool, BenchError> {
    check_devices()?;
    let runtime = NnRuntime::open(0, cudakit::Options::default())?;
    let stream = runtime.stream();
    let mut kernel = HeadRecurrence::load(&runtime, hidden)?;
    let w_hh = synthetic(GATES * hidden * hidden, 11, 2.0 / (hidden as f64).sqrt());
    let weights = HeadWeights::upload(stream, hidden, &w_hh, &synthetic(hidden, 12, 1.0), 0.0)?;
    let gates = stream
        .clone_htod(&synthetic(steps * GATES * hidden, 13, 2.0))
        .map_err(cudakit::Error::from)?;
    let start = stream
        .alloc_zeros::<f32>(2 * hidden)
        .map_err(cudakit::Error::from)?;
    let mut end = stream
        .alloc_zeros::<f32>(2 * hidden)
        .map_err(cudakit::Error::from)?;
    let mut probs = stream
        .alloc_zeros::<f32>(steps)
        .map_err(cudakit::Error::from)?;
    let ms = median_ms(&runtime, iters, || {
        kernel.run(
            stream,
            &weights,
            HeadRun {
                gates: &gates.slice(..),
                steps,
                state_in: &start.slice(..),
                state_out: &mut end.slice_mut(..),
                probs: &mut probs.slice_mut(..),
            },
        )
    })?;
    println!(
        "{}",
        json!({
            "device": runtime.compute_capability().to_string(),
            "steps": steps, "hidden": hidden, "launch_ms": ms,
            "us_per_step": ms * 1e3 / steps as f64, "iters": iters,
        })
    );
    Ok(true)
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
        Command::Lstm {
            batch,
            steps,
            input,
            hidden,
            ragged,
            iters,
        } => lstm(
            LstmShape {
                batch,
                steps,
                input,
                hidden,
            },
            ragged,
            iters,
        ),
        Command::LstmHead {
            steps,
            hidden,
            iters,
        } => lstm_head(steps, hidden, iters),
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
