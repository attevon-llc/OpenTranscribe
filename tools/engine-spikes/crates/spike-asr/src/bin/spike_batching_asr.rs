//! S14, ASR half: dynamic batching in front of the scriptrs scheduler and CT2 `generate`.
//!
//! Poisson arrivals (seeded) at 25/50/90 % of the model's solo capacity, batch caps 1, 2, 4, 8,
//! 16, 32 and `max_queue_delay` 0, 2, 5, 10 ms, with the Triton dynamic-batcher rule (dispatch at
//! the cap or when the oldest request has waited the delay, one batch at a time). A request is one
//! 30 s window. Per cell: throughput, p50/p95 of queue, compute and total, mean batch size and the
//! NVML VRAM peak; per (delay, load) group the knee (smallest cap within 5 % of peak throughput
//! whose p95 total meets `--p95-budget-ms`). For the scriptrs model each cap also builds the
//! scheduler with that `max_batch` (and `decoder_rows` at least 64), so "batch size" is driven
//! through the scheduler's own knobs. Solo capacity is measured first at the largest cap.
//!
//! Run with `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=<n>` (never GPU 0).

use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use scriptrs::{LongFormTranscriptionPipeline, SchedulerConfig};
use serde_json::{Value, json};
use spike_asr::batching_exec::SchedulerExec;
use spike_asr::inputs::InputArgs;
use spike_asr::parakeet::{self, ModelArg, PrecisionArg, SCRIPTRS_VERSION};
use spike_asr::parakeet_modes::load_all;
use spike_asr_common::batching::{BatchPolicy, CellReport, Executor, knee, report, run_realtime};
use spike_asr_common::poisson::arrivals;
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;
use spike_asr_common::vram::{DEFAULT_INTERVAL, VramSampler};

#[derive(Parser)]
#[command(about = "S14 (ASR): dynamic-batching sweep for the scriptrs scheduler and CT2 generate")]
struct Cli {
    /// Batch caps.
    #[arg(long, value_delimiter = ',', default_value = "1,2,4,8,16,32")]
    batches: Vec<usize>,
    /// `max_queue_delay` values, ms.
    #[arg(long, value_delimiter = ',', default_value = "0,2,5,10")]
    delays_ms: Vec<f64>,
    /// Offered load as fractions of solo capacity.
    #[arg(long, value_delimiter = ',', default_value = "0.25,0.5,0.9")]
    loads: Vec<f64>,
    /// Seconds of arrivals per cell.
    #[arg(long, default_value_t = 20.0)]
    cell_seconds: f64,
    /// p95 total-latency budget for the knee, ms.
    #[arg(long, default_value_t = 1000.0)]
    p95_budget_ms: f64,
    /// Arrival seed.
    #[arg(long, default_value_t = 14)]
    seed: u64,
    /// Audio the 30 s request window is cut from (at 60 s).
    #[command(flatten)]
    inputs: InputArgs,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
    #[command(subcommand)]
    engine: Engine,
}

#[derive(Subcommand)]
enum Engine {
    /// The scriptrs scheduler (Parakeet).
    Scriptrs {
        /// Native models directory.
        #[arg(long)]
        models_dir: PathBuf,
        /// Checkpoint.
        #[arg(long, value_enum, default_value = "v2")]
        model: ModelArg,
    },
    /// CT2 generate (Whisper).
    #[cfg(feature = "ct2")]
    Ct2 {
        /// CT2 model directory.
        #[arg(long)]
        model_dir: PathBuf,
    },
}

/// Back-to-back full batches for `seconds`: requests per second at saturation.
fn capacity(exec: &dyn Executor, batch: usize, seconds: f64) -> Result<f64> {
    exec.run_batch(batch)
        .map_err(|e| anyhow::anyhow!(e.to_string()))?;
    let (start, mut served) = (Instant::now(), 0usize);
    while start.elapsed() < Duration::from_secs_f64(seconds) {
        exec.run_batch(batch)
            .map_err(|e| anyhow::anyhow!(e.to_string()))?;
        served += batch;
    }
    Ok(served as f64 / start.elapsed().as_secs_f64())
}

struct Sweep<'a> {
    cli: &'a Cli,
    gpu: u32,
    capacity: f64,
}

impl Sweep<'_> {
    fn cells(&self, exec: &dyn Executor, batch: usize) -> Result<Vec<(CellReport, u64)>> {
        let mut out = Vec::new();
        for delay in &self.cli.delays_ms {
            for load in &self.cli.loads {
                let policy = BatchPolicy {
                    max_batch: batch,
                    max_queue_delay: Duration::from_secs_f64(delay / 1000.0),
                };
                let rate = self.capacity * load;
                let times = arrivals(rate, self.cli.cell_seconds, self.cli.seed);
                let sampler = VramSampler::start(self.gpu, DEFAULT_INTERVAL)?;
                let outcome = run_realtime(exec, &times, policy)
                    .map_err(|e| anyhow::anyhow!(e.to_string()))?;
                let peak = sampler.stop().device_peak_bytes;
                out.push((report(policy, *load, rate, &outcome), peak));
            }
        }
        Ok(out)
    }
}

fn knees(cli: &Cli, rows: &[(CellReport, u64)]) -> Vec<Value> {
    let mut out = Vec::new();
    for delay in &cli.delays_ms {
        for load in &cli.loads {
            let group: Vec<CellReport> = rows
                .iter()
                .filter(|(r, _)| r.max_queue_delay_ms == *delay && r.load_fraction == *load)
                .map(|(r, _)| r.clone())
                .collect();
            out.push(json!({"max_queue_delay_ms": delay, "load_fraction": load,
                "knee_max_batch": knee(&group, 0.05, cli.p95_budget_ms)}));
        }
    }
    out
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let run = GpuRun::begin()?;
    let gpu = run.target.physical_index;
    let files = load_all(&cli.inputs.recordings()?)?;
    let first = files.first().context("no input")?;
    let window: Arc<[f32]> = Arc::from(
        first
            .samples
            .get(60 * 16_000..90 * 16_000)
            .context("recording shorter than 90 s")?,
    );
    let mut result = SpikeResult::new(
        "S14",
        "spike-batching-asr",
        json!({"batches": cli.batches, "delays_ms": cli.delays_ms,
        "loads": cli.loads, "cell_seconds": cli.cell_seconds, "seed": cli.seed}),
    );
    result.pin("scriptrs", SCRIPTRS_VERSION);
    let top = cli.batches.iter().copied().max().unwrap_or(1);
    let (model_name, rows, solo): (&str, Vec<(CellReport, u64)>, f64) = match &cli.engine {
        Engine::Scriptrs { models_dir, model } => {
            let build = |cap: usize| -> Result<_> {
                let cfg = SchedulerConfig {
                    max_batch: cap,
                    min_batch: cap.min(SchedulerConfig::DEFAULT_MIN_BATCH),
                    decoder_rows: cap.max(SchedulerConfig::DEFAULT_DECODER_ROWS),
                    ..SchedulerConfig::default()
                };
                let bundle = parakeet::bundle(models_dir, *model, PrecisionArg::Fp16);
                Ok(LongFormTranscriptionPipeline::from_bundle(bundle)?.into_scheduler(cfg)?)
            };
            let solo = {
                let scheduler = build(top)?;
                capacity(
                    &SchedulerExec {
                        scheduler: &scheduler,
                        window: Arc::clone(&window),
                    },
                    top,
                    15.0,
                )?
            };
            let sweep = Sweep {
                cli: &cli,
                gpu,
                capacity: solo,
            };
            let mut rows = Vec::new();
            for cap in &cli.batches {
                let scheduler = build(*cap)?;
                rows.extend(sweep.cells(
                    &SchedulerExec {
                        scheduler: &scheduler,
                        window: Arc::clone(&window),
                    },
                    *cap,
                )?);
            }
            (model.label(), rows, solo)
        }
        #[cfg(feature = "ct2")]
        Engine::Ct2 { model_dir } => {
            use spike_asr::batching_exec::Ct2Exec;
            use spike_asr::whisper_ct2::{ComputeArg, Ct2Whisper, DeviceArg};
            let model = Ct2Whisper::load(model_dir, DeviceArg::Cuda, ComputeArg::Int8Float16)?;
            result.pin("ct2rs", spike_asr::whisper_ct2::CT2RS_VERSION);
            let mel = spike_asr_common::mel::log_mel(&window, model.n_mels())
                .context("window too short")?;
            let exec = Ct2Exec {
                model: &model,
                window: mel.window(0),
            };
            let solo = capacity(&exec, top, 15.0)?;
            let sweep = Sweep {
                cli: &cli,
                gpu,
                capacity: solo,
            };
            let mut rows = Vec::new();
            for cap in &cli.batches {
                rows.extend(sweep.cells(&exec, *cap)?);
            }
            ("whisper-ct2", rows, solo)
        }
    };
    result.metrics = json!({"model": model_name, "solo_capacity_requests_per_s": solo,
        "cells": rows.iter().map(|(r, peak)| json!({"cell": r, "vram_peak_bytes": peak})).collect::<Vec<_>>(),
        "knees": knees(&cli, &rows)});
    run.finish(&mut result);
    Ok(result.write(&cli.result)?)
}
