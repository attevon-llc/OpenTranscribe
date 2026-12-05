//! S6: Nemotron streaming (scriptrs `StreamingModel`) at 8/16/32/64 streams and 160/560 ms
//! chunks, then `--contend`: 32 live streams while another engine saturates the GPU.
//!
//! Result `metrics`: `runs[]` of `{streams, chunk_ms, chunk_latency_ms{p50,p95,p99,..},
//! aggregate_rt, overruns, rounds}`; with `--contend`, `contention{baseline, parakeet[],
//! ct2[], largest_parakeet_cap_p95_le_150ms, largest_ct2_batch_p95_le_150ms}`. Streams are fed
//! in real time unless `--unpaced`. Run with `CUDA_VISIBLE_DEVICES=<n>` (never GPU 0).
//!
//! The Nemotron model is operator-downloaded for M0 and never committed; its NVIDIA Open Model
//! License line is recorded through `--licence-note`.

use std::path::PathBuf;
use std::sync::Arc;

use anyhow::{Context, Result};
use clap::Parser;
use scriptrs::{LongFormTranscriptionPipeline, SchedulerConfig};
use serde_json::{Value, json};
use spike_asr::inputs::{InputArgs, write_json};
use spike_asr::parakeet::{self, ModelArg, PrecisionArg, SCRIPTRS_VERSION};
use spike_asr::parakeet_modes::load_all;
use spike_asr::stream::{load_model, run_streams, saturate_scheduler, with_background};
use spike_asr_common::contention::{Cell, LIVE_P95_BUDGET_MS, largest_within_budget};
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;

#[derive(Parser)]
#[command(about = "S6: Nemotron streaming capacity and contention (scriptrs, native CUDA)")]
struct Cli {
    /// Nemotron native dir (`model.safetensors`, `vocab.txt`).
    #[arg(long)]
    nemotron_dir: PathBuf,
    /// Chunk lengths, ms (80, 160, 560, 1120).
    #[arg(long, value_delimiter = ',', default_value = "160,560")]
    chunk_ms: Vec<u32>,
    /// Stream counts.
    #[arg(long, value_delimiter = ',', default_value = "8,16,32,64")]
    streams: Vec<usize>,
    /// Audio seconds per stream per run.
    #[arg(long, default_value_t = 60.0)]
    seconds: f64,
    /// Feed as fast as processed instead of in real time.
    #[arg(long)]
    unpaced: bool,
    /// Encoder precision.
    #[arg(long, value_enum, default_value = "fp16")]
    precision: PrecisionArg,
    /// Also run the contention sweep.
    #[arg(long)]
    contend: bool,
    /// Parakeet native models dir for the scheduler load.
    #[arg(long)]
    parakeet_dir: Option<PathBuf>,
    /// Parakeet checkpoint for the scheduler load.
    #[arg(long, value_enum, default_value = "v2")]
    parakeet_model: ModelArg,
    /// Scheduler `max_batch` caps to try (the largest is the default 32).
    #[arg(long, value_delimiter = ',', default_value = "32,16,8,4")]
    parakeet_caps: Vec<usize>,
    /// CT2 Whisper model dir for the `generate` load (needs the `ct2` feature).
    #[arg(long)]
    ct2_dir: Option<PathBuf>,
    /// CT2 `generate` batch sizes.
    #[arg(long, value_delimiter = ',', default_value = "4,8,16")]
    ct2_batches: Vec<usize>,
    /// Licence line of the Nemotron weights.
    #[arg(long, default_value = "")]
    licence_note: String,
    /// Audio sources for the streams.
    #[command(flatten)]
    inputs: InputArgs,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
}

fn summary_p95(run: &spike_asr::stream::StreamRun) -> f64 {
    run.chunk_latency_ms
        .as_ref()
        .map_or(f64::INFINITY, |s| s.p95)
}

#[cfg(feature = "ct2")]
fn ct2_contention(
    cli: &Cli,
    model: &scriptrs::StreamingModel,
    sources: &[Arc<[f32]>],
    paced: bool,
) -> Result<(Vec<Cell>, Vec<Value>)> {
    use spike_asr::whisper_ct2::{ComputeArg, Ct2Whisper, DeviceArg};
    use spike_asr_common::mel::log_mel;
    let (mut cells, mut rows) = (Vec::new(), Vec::new());
    let Some(dir) = &cli.ct2_dir else {
        return Ok((cells, rows));
    };
    let ct2 = Ct2Whisper::load(dir, DeviceArg::Cuda, ComputeArg::Int8Float16)?;
    let mel = log_mel(&sources[0][..30 * 16_000], ct2.n_mels()).context("source too short")?;
    let window = mel.window(0);
    for batch in &cli.ct2_batches {
        let (measured, bursts) = with_background(
            |stop| {
                let mut n = 0u64;
                while !stop.load(std::sync::atomic::Ordering::Acquire) {
                    ct2.generate_burst(&window, *batch, "en")?;
                    n += 1;
                }
                Ok(n)
            },
            || run_streams(model, sources, 32, cli.seconds, paced),
        )?;
        cells.push(Cell {
            batch_class: *batch,
            p95_ms: summary_p95(&measured),
        });
        rows.push(json!({"batch": batch, "background_bursts": bursts, "live": measured}));
    }
    Ok((cells, rows))
}

/// Without the `ct2` feature there is no CT2 load to run.
#[cfg(not(feature = "ct2"))]
fn ct2_contention(
    _: &Cli,
    _: &scriptrs::StreamingModel,
    _: &[Arc<[f32]>],
    _: bool,
) -> Result<(Vec<Cell>, Vec<Value>)> {
    Ok((Vec::new(), Vec::new()))
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let run = GpuRun::begin()?;
    let files = load_all(&cli.inputs.recordings()?)?;
    let sources: Vec<Arc<[f32]>> = files.iter().map(|f| Arc::clone(&f.samples)).collect();
    let paced = !cli.unpaced;
    let max_streams = cli.streams.iter().copied().max().unwrap_or(1);
    let mut result = SpikeResult::new(
        "S6",
        "spike-stream",
        json!({"chunk_ms": cli.chunk_ms,
        "streams": cli.streams, "seconds": cli.seconds, "paced": paced, "contend": cli.contend}),
    );
    result.pin("scriptrs", SCRIPTRS_VERSION);
    result
        .notes
        .push(format!("Nemotron weights licence: {}", cli.licence_note));

    let mut runs = Vec::new();
    for chunk_ms in &cli.chunk_ms {
        let model = load_model(&cli.nemotron_dir, *chunk_ms, max_streams, cli.precision)?;
        // one warm-up pass captures the CUDA graphs before anything is timed
        run_streams(&model, &sources, max_streams.min(8), 5.0, false)?;
        for n in &cli.streams {
            runs.push(serde_json::to_value(run_streams(
                &model,
                &sources,
                *n,
                cli.seconds,
                paced,
            )?)?);
        }
    }

    let mut contention = Value::Null;
    if cli.contend {
        let model = load_model(&cli.nemotron_dir, 160, 32, cli.precision)?;
        run_streams(&model, &sources, 8, 5.0, false)?;
        let baseline = run_streams(&model, &sources, 32, cli.seconds, paced)?;
        let mut parakeet_cells = Vec::new();
        let mut parakeet_rows = Vec::new();
        if let Some(dir) = &cli.parakeet_dir {
            let clip: Arc<[f32]> = Arc::from(
                sources[0]
                    .get(..30 * 16_000)
                    .context("source shorter than 30 s")?,
            );
            for cap in &cli.parakeet_caps {
                let bundle = parakeet::bundle(dir, cli.parakeet_model, PrecisionArg::Fp16);
                let sched_cfg = SchedulerConfig {
                    max_batch: *cap,
                    decoder_rows: (*cap).max(SchedulerConfig::DEFAULT_DECODER_ROWS),
                    min_batch: (*cap).min(SchedulerConfig::DEFAULT_MIN_BATCH),
                    ..SchedulerConfig::default()
                };
                let scheduler = LongFormTranscriptionPipeline::from_bundle(bundle)?
                    .into_scheduler(sched_cfg)?;
                let (measured, requests) = with_background(
                    |stop| saturate_scheduler(&scheduler, &clip, 4, stop),
                    || run_streams(&model, &sources, 32, cli.seconds, paced),
                )?;
                parakeet_cells.push(Cell {
                    batch_class: *cap,
                    p95_ms: summary_p95(&measured),
                });
                parakeet_rows.push(
                    json!({"max_batch": cap, "background_requests": requests, "live": measured}),
                );
            }
        }
        let (ct2_cells, ct2_rows) = ct2_contention(&cli, &model, &sources, paced)?;
        contention = json!({
            "baseline": baseline, "parakeet": parakeet_rows, "ct2": ct2_rows,
            "budget_ms": LIVE_P95_BUDGET_MS,
            "largest_parakeet_cap_p95_le_150ms": largest_within_budget(&parakeet_cells, LIVE_P95_BUDGET_MS),
            "largest_ct2_batch_p95_le_150ms": largest_within_budget(&ct2_cells, LIVE_P95_BUDGET_MS),
        });
    }
    result.metrics = json!({"runs": runs, "contention": contention});
    run.finish(&mut result);
    write_json(&cli.result, &serde_json::to_value(&result)?)
}
