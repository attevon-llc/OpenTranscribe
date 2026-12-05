//! S14, diarization half: the dynamic-batching sweep.
//!
//! `--model embedding` drives `EmbeddingModel::embed_batch` from a seeded Poisson arrival
//! generator at 25%, 50% and 90% of the measured peak throughput, with batch sizes 1, 2, 4, 8, 16
//! and 32 and a `max_queue_delay` of 0, 2, 5 and 10 ms, using our own batcher in front of the
//! model (Triton dynamic-batcher semantics, see `spike_diar::batching`). Per cell: throughput,
//! p50/p95 of queue and compute time, mean batch size. The knee per load is the smallest batch
//! within 5% of the peak throughput whose p95 (queue plus compute) meets `--budget-ms`.
//!
//! `--model segmentation` cannot drive speakrs' segmentation model alone: in 0.8.1
//! `SegmentationModel` has no public predict, only the pipeline does. It measures the pipeline's
//! `run_inference_only` (segmentation plus embedding) on clips of 1, 2, 4, 8, 16 and 32
//! segmentation windows back to back, and reports the windows-per-second knee. There is no
//! arrival process in that mode, because speakrs batches windows within one clip, not across
//! callers; the `notes` field of the result says so.
//!
//! The target card comes from `CUDA_VISIBLE_DEVICES` (one integer, not 0) with
//! `CUDA_DEVICE_ORDER=PCI_BUS_ID`.

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use clap::{Parser, ValueEnum};
use serde::Serialize;
use spike_common::gpu::GpuTarget;
use spike_common::result::RunRecord;
use spike_common::stats::Summary;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, SpikeError, wav};
use spike_diar::batching::{CellSummary, Policy, knee};
use spike_diar::cli::{MathArg, ModeArg};
use spike_diar::engine::{self, EngineConfig};
use spike_diar::sweep::{Inputs, run_cell, solo_throughput};

/// Which model to sweep.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
enum Model {
    /// The speaker-embedding model through `embed_batch`.
    Embedding,
    /// Segmentation plus embedding through the pipeline, by windows per call.
    Segmentation,
}

/// S14 (diarization): dynamic-batching sweep.
#[derive(Debug, Parser)]
#[command(version, about)]
struct Args {
    /// Which model to sweep.
    #[arg(long, value_enum, default_value_t = Model::Embedding)]
    model: Model,
    /// 16 kHz mono WAV the windows are cut from (at least 6 minutes for the segmentation sweep).
    #[arg(long)]
    audio: PathBuf,
    /// Output directory for `S14-diar-<model>.json`.
    #[arg(long)]
    out_dir: PathBuf,
    /// Batch sizes (embedding) or windows per call (segmentation).
    #[arg(long, value_delimiter = ',', default_values_t = [1, 2, 4, 8, 16, 32])]
    batches: Vec<usize>,
    /// Maximum queue delays in milliseconds (embedding only).
    #[arg(long, value_delimiter = ',', default_values_t = [0, 2, 5, 10])]
    delays_ms: Vec<u64>,
    /// Arrival rates as fractions of the measured peak throughput (embedding only).
    #[arg(long, value_delimiter = ',', default_values_t = [0.25, 0.5, 0.9])]
    loads: Vec<f64>,
    /// Requests per cell (embedding only).
    #[arg(long, default_value_t = 2000)]
    requests: usize,
    /// p95 budget for the knee, milliseconds.
    #[arg(long, default_value_t = 150.0)]
    budget_ms: f64,
    /// Timed batches (embedding) or calls (segmentation) per solo measurement.
    #[arg(long, default_value_t = 50)]
    iterations: usize,
    /// Arrival generator seed.
    #[arg(long, default_value_t = 1)]
    seed: u64,
    /// speakrs CUDA mode.
    #[arg(long, value_enum, default_value_t = ModeArg::Cuda)]
    speakrs_mode: ModeArg,
    /// Embedding arithmetic.
    #[arg(long, value_enum, default_value_t = MathArg::Tf32)]
    math: MathArg,
    /// Local speakrs model directory; omit to download.
    #[arg(long)]
    models_dir: Option<PathBuf>,
}

#[derive(Debug, Serialize)]
struct Cell {
    load: f64,
    rate_per_s: f64,
    batch: usize,
    max_queue_delay_ms: u64,
    throughput_per_s: f64,
    mean_batch: f64,
    queue_ms: Option<Summary>,
    compute_ms: Option<Summary>,
    total_ms: Option<Summary>,
    vram_peak_bytes: u64,
}

#[derive(Debug, Serialize)]
struct Knee {
    load: f64,
    batch: Option<usize>,
}

#[derive(Debug, Serialize)]
struct SweepData {
    model: &'static str,
    notes: &'static str,
    /// Back-to-back windows per second at each batch size.
    solo_throughput_per_s: Vec<(usize, f64)>,
    peak_throughput_per_s: f64,
    budget_ms: f64,
    cells: Vec<Cell>,
    knee: Vec<Knee>,
}

fn main() -> ExitCode {
    match run(&Args::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("spike-batching-diar: {error}");
            ExitCode::FAILURE
        }
    }
}

fn run(args: &Args) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let audio = wav::read_mono_16k(&args.audio)?;
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
    let data = match args.model {
        Model::Embedding => sweep_embedding(args, target, &audio)?,
        Model::Segmentation => sweep_segmentation(args, &audio)?,
    };
    let vram = sampler.finish()?;
    let name = match args.model {
        Model::Embedding => "S14-diar-embedding.json",
        Model::Segmentation => "S14-diar-segmentation.json",
    };
    RunRecord::new("S14", "spike-batching-diar", data)
        .with_gpu(target, vram)
        .write_json(&args.out_dir.join(name))
}

fn sweep_embedding(args: &Args, target: GpuTarget, audio: &[f32]) -> Result<SweepData> {
    let bundle = engine_bundle(args)?;
    let mut model = spike_diar::embed::embedding_model(&bundle, args.speakrs_mode, args.math)?;
    let inputs = Inputs::from_audio(audio, 64)?;
    let mut solo = Vec::new();
    for &batch in &args.batches {
        solo.push((
            batch,
            solo_throughput(&mut model, &inputs, batch, args.iterations)?,
        ));
    }
    let peak = solo
        .iter()
        .map(|(_, throughput)| *throughput)
        .fold(0.0_f64, f64::max);

    let mut cells = Vec::new();
    for &load in &args.loads {
        for &batch in &args.batches {
            for &delay_ms in &args.delays_ms {
                let policy = Policy {
                    batch,
                    max_queue_delay: Duration::from_millis(delay_ms),
                };
                let rate = peak * load;
                let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
                let run = run_cell(&mut model, &inputs, rate, args.requests, policy, args.seed)?;
                let vram = sampler.finish()?;
                let total: Vec<f64> = run
                    .queue_ms
                    .iter()
                    .zip(&run.compute_ms)
                    .map(|(q, c)| q + c)
                    .collect();
                cells.push(Cell {
                    load,
                    rate_per_s: rate,
                    batch,
                    max_queue_delay_ms: delay_ms,
                    throughput_per_s: args.requests as f64 / run.wall_s,
                    mean_batch: run.batch_sizes.iter().sum::<usize>() as f64
                        / run.batch_sizes.len().max(1) as f64,
                    queue_ms: Summary::of(&run.queue_ms),
                    compute_ms: Summary::of(&run.compute_ms),
                    total_ms: Summary::of(&total),
                    vram_peak_bytes: vram.peak_bytes,
                });
            }
        }
    }
    let knees = args
        .loads
        .iter()
        .map(|&load| knee_for(&cells, load, args.budget_ms))
        .collect();
    Ok(SweepData {
        model: "embedding",
        notes: "capacity is the best back-to-back throughput over the batch sizes; arrival rate is \
                load x capacity; the knee is the smallest batch within 5% of the peak throughput of \
                its load whose p95 (queue plus compute) meets the budget, over every delay",
        solo_throughput_per_s: solo,
        peak_throughput_per_s: peak,
        budget_ms: args.budget_ms,
        cells,
        knee: knees,
    })
}

fn knee_for(cells: &[Cell], load: f64, budget_ms: f64) -> Knee {
    let summaries: Vec<CellSummary> = cells
        .iter()
        .filter(|c| (c.load - load).abs() < 1e-9)
        .filter_map(|c| {
            Some(CellSummary {
                batch: c.batch,
                throughput_per_s: c.throughput_per_s,
                p95_total_ms: c.total_ms.as_ref()?.p95,
            })
        })
        .collect();
    Knee {
        load,
        batch: knee(&summaries, 0.05, budget_ms),
    }
}

fn engine_bundle(args: &Args) -> Result<speakrs::ModelBundle> {
    spike_diar::embed::model_bundle(args.models_dir.as_deref(), args.speakrs_mode)
}

fn sweep_segmentation(args: &Args, audio: &[f32]) -> Result<SweepData> {
    let config = EngineConfig {
        mode: args.speakrs_mode,
        segmentation_math: MathArg::Fp32,
        embedding_math: args.math,
        models_dir: args.models_dir.clone(),
    };
    let mut pipeline = engine::build_pipeline(&config)?;
    let step_s = pipeline.segmentation_step();
    let mut solo = Vec::new();
    let mut cells = Vec::new();
    for &windows in &args.batches {
        // a clip of one 10 s window plus (windows - 1) steps holds exactly `windows` windows
        let clip_s = 10.0 + (windows.saturating_sub(1)) as f64 * step_s;
        let clip = wav::slice_seconds(audio, 0.0, clip_s);
        let mut seconds = Vec::new();
        for step in 0..args.iterations + 3 {
            let started = Instant::now();
            pipeline
                .run_inference_only(clip)
                .map_err(|e| SpikeError::engine("run_inference_only", e))?;
            if step >= 3 {
                seconds.push(started.elapsed().as_secs_f64());
            }
        }
        let busy: f64 = seconds.iter().sum();
        let throughput = (args.iterations * windows) as f64 / busy;
        solo.push((windows, throughput));
        let millis: Vec<f64> = seconds.iter().map(|s| s * 1e3).collect();
        cells.push(Cell {
            load: 1.0,
            rate_per_s: throughput,
            batch: windows,
            max_queue_delay_ms: 0,
            throughput_per_s: throughput,
            mean_batch: windows as f64,
            queue_ms: None,
            compute_ms: Summary::of(&millis),
            total_ms: Summary::of(&millis),
            vram_peak_bytes: 0,
        });
    }
    let peak = solo.iter().map(|(_, t)| *t).fold(0.0_f64, f64::max);
    let knees = vec![knee_for(&cells, 1.0, args.budget_ms)];
    Ok(SweepData {
        model: "segmentation",
        notes: "SegmentationModel has no public predict in speakrs 0.8.1; each call is the whole \
                inference stage (segmentation plus embedding) on a clip of N windows, back to back, \
                with no arrival process because speakrs batches windows within a clip",
        solo_throughput_per_s: solo,
        peak_throughput_per_s: peak,
        budget_ms: args.budget_ms,
        cells,
        knee: knees,
    })
}
