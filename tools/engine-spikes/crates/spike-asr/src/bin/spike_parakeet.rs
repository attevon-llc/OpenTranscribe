//! S2: Parakeet TDT on the pinned scriptrs, long-form and scheduler, with VRAM sampling.
//!
//! Modes (subcommands):
//! - `long-form`: one file at a time through `LongFormTranscriptionPipeline`; writes
//!   `ot-parity-hyp/v1` per file under `--out-dir/<system>/` (words by the dialogrs rule, speaker
//!   unset). With `--speech-edges` (`{"ES2004a": [[start, end], ...]}` from S1's segmentation) it
//!   also writes `<system>-snap/` with word boundaries snapped to speech edges within +-80 ms.
//! - `scheduler`: `--clients 1,4,16,64` closed-loop submitters; `--decoder-rows`, `--max-batch`,
//!   `--min-batch`, `--frames-per-batch` override `SchedulerConfig` (the scheduler has no
//!   `batch_size`; that field belongs to `LongFormConfig`, see `long-form --batch-size`).
//! - `cache-growth`: free VRAM before load, after load, after a sweep over clip shapes.
//! - `fairness`: 20 clips of 30 s alone versus behind a long file submitted first.
//!
//! Result: one `ot-spike-result/v1` JSON (`--result`); `metrics` per mode as built in
//! `spike_asr::parakeet_modes`. Run with `CUDA_VISIBLE_DEVICES=<n>` (never GPU 0).

use std::path::PathBuf;

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use scriptrs::{LongFormConfig, LongFormMode, LongFormTranscriptionPipeline};
use serde_json::json;
use spike_asr::inputs::{InputArgs, write_json};
use spike_asr::parakeet::{self, ModelArg, PrecisionArg, SCRIPTRS_VERSION};
use spike_asr::parakeet_modes::{self as modes, Sink, SpeechEdges};
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;
use spike_asr_common::vram::free_bytes;

#[derive(Parser)]
#[command(about = "S2: Parakeet long-form and scheduler spike (scriptrs, native CUDA)")]
struct Cli {
    /// Parakeet checkpoint.
    #[arg(long, value_enum, default_value = "v2")]
    model: ModelArg,
    /// Native models directory (`parakeet-v2|v3/`, `vad/`), provisioned offline.
    #[arg(long)]
    models_dir: PathBuf,
    /// Encoder precision.
    #[arg(long, value_enum, default_value = "fp16")]
    precision: PrecisionArg,
    /// Use VAD-backed long-form planning instead of overlap windows.
    #[arg(long)]
    vad: bool,
    /// Where `ot-parity-hyp/v1` files go.
    #[arg(long)]
    out_dir: PathBuf,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
    #[command(flatten)]
    inputs: InputArgs,
    #[command(subcommand)]
    mode: Mode,
}

#[derive(Subcommand)]
enum Mode {
    /// One file at a time through the long-form pipeline.
    LongForm {
        /// Windows per model call (`LongFormConfig::batch_size`).
        #[arg(long)]
        batch_size: Option<usize>,
        /// S1 speech edges JSON, enabling the snap variant.
        #[arg(long)]
        speech_edges: Option<PathBuf>,
    },
    /// Concurrent clients through `TranscriptionScheduler`.
    Scheduler {
        /// Client counts to sweep.
        #[arg(long, value_delimiter = ',', default_value = "1,4,16,64")]
        clients: Vec<usize>,
        /// Passes over the file list per client count.
        #[arg(long, default_value_t = 1)]
        rounds: usize,
        /// `SchedulerConfig::decoder_rows`.
        #[arg(long)]
        decoder_rows: Option<usize>,
        /// `SchedulerConfig::max_batch`.
        #[arg(long)]
        max_batch: Option<usize>,
        /// `SchedulerConfig::min_batch`.
        #[arg(long)]
        min_batch: Option<usize>,
        /// `SchedulerConfig::frames_per_batch`.
        #[arg(long)]
        frames_per_batch: Option<usize>,
    },
    /// Free VRAM across a sweep of window shapes.
    CacheGrowth,
    /// Clip latency alone versus behind a long file.
    Fairness {
        /// The long file (default: the longest input).
        #[arg(long)]
        big: Option<PathBuf>,
        /// Number of 30 s clips.
        #[arg(long, default_value_t = 20)]
        clips: usize,
    },
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let run = GpuRun::begin()?;
    let gpu = run.target.physical_index;
    let free_before_load = free_bytes(gpu)?;
    let recs = cli.inputs.recordings()?;
    let files = modes::load_all(&recs)?;
    let system = format!("spike-{}-{:?}", cli.model.label(), cli.precision).to_lowercase();
    let meta = json!({"asr_provider": "scriptrs", "asr_model": cli.model.label(),
        "precision": format!("{:?}", cli.precision), "vad": cli.vad});
    let sink = Sink {
        out_dir: &cli.out_dir,
        system: &system,
        meta: &meta,
    };

    let bundle = parakeet::bundle(&cli.models_dir, cli.model, cli.precision);
    let mut config = LongFormConfig::for_bundle(&bundle);
    if cli.vad {
        config.mode = LongFormMode::Vad;
    }
    let args = json!({"model": cli.model.label(), "precision": format!("{:?}", cli.precision), "vad": cli.vad,
        "inputs": files.iter().map(|f| f.id.clone()).collect::<Vec<_>>()});
    let mut result = SpikeResult::new("S2", "spike-parakeet", args);
    result.pin("scriptrs", SCRIPTRS_VERSION);
    result.notes.push(format!(
        "model card licence: {} is CC-BY-4.0 (NVIDIA model card)",
        cli.model.label()
    ));

    result.metrics = match cli.mode {
        Mode::LongForm {
            batch_size,
            speech_edges,
        } => {
            if let Some(n) = batch_size {
                config.batch_size = n;
            }
            let edges: Option<SpeechEdges> = match speech_edges {
                Some(path) => Some(serde_json::from_str(
                    &std::fs::read_to_string(&path).with_context(|| path.display().to_string())?,
                )?),
                None => None,
            };
            let pipeline = LongFormTranscriptionPipeline::from_bundle(bundle)?;
            modes::long_form(&pipeline, &config, &files, &sink, edges.as_ref())?
        }
        Mode::Scheduler {
            clients,
            rounds,
            decoder_rows,
            max_batch,
            min_batch,
            frames_per_batch,
        } => {
            let sched_cfg =
                modes::scheduler_config(decoder_rows, max_batch, min_batch, frames_per_batch);
            let scheduler =
                LongFormTranscriptionPipeline::from_bundle(bundle)?.into_scheduler(sched_cfg)?;
            let mut rows = Vec::new();
            for n in clients {
                rows.push(modes::scheduler_run(&scheduler, &files, n, rounds)?);
            }
            json!({"mode": "scheduler", "config": {"decoder_rows": sched_cfg.decoder_rows,
                "max_batch": sched_cfg.max_batch, "min_batch": sched_cfg.min_batch,
                "frames_per_batch": sched_cfg.frames_per_batch}, "runs": rows})
        }
        Mode::CacheGrowth => {
            let scheduler = LongFormTranscriptionPipeline::from_bundle(bundle)?
                .into_scheduler(Default::default())?;
            let source = files.first().context("no input")?;
            modes::cache_growth(gpu, free_before_load, &scheduler, source)?
        }
        Mode::Fairness { big, clips } => {
            let scheduler = LongFormTranscriptionPipeline::from_bundle(bundle)?
                .into_scheduler(Default::default())?;
            let big_loaded;
            let big_ref = match big {
                Some(path) => {
                    let rec = spike_asr::inputs::Recording {
                        id: "big".into(),
                        path,
                    };
                    big_loaded = modes::load_all(&[rec])?;
                    big_loaded.first().context("big file")?
                }
                None => files
                    .iter()
                    .max_by(|a, b| a.duration_s().total_cmp(&b.duration_s()))
                    .context("no input")?,
            };
            let source = files.first().context("no input")?;
            modes::fairness(&scheduler, big_ref, source, clips)?
        }
    };
    run.finish(&mut result);
    write_json(&cli.result, &serde_json::to_value(&result)?)
}
