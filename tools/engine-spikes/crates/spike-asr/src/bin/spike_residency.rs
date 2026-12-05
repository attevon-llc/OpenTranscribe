//! S7: speakrs + Parakeet (capped batch) + Whisper (CT2 int8_float16, batch 8) and optionally
//! Nemotron with N streams, resident together on one card.
//!
//! Records free VRAM after loading and warming each engine in `--order`, the NVML floor and peak
//! over a `--minutes` mixed run (every engine looping in its own thread), and free VRAM across
//! `--cycles` Whisper load/evict cycles. Repeat the invocation for the plan's variants: three
//! orders (Parakeet first, Parakeet last, and with the cache-budget patch once L1-I item 1 has a
//! branch: that leg is not runnable from this lane), large-v3 instead of turbo, with and without
//! `nemotron` in `--order`. `answer` states whether the set stayed under the card's memory.
//!
//! Run with `CUDA_VISIBLE_DEVICES=<n>` (never GPU 0).

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result};
use clap::Parser;
use serde_json::json;
use spike_asr::inputs::{InputArgs, write_json};
use spike_asr::parakeet::{ModelArg, SCRIPTRS_VERSION};
use spike_asr::parakeet_modes::load_all;
use spike_asr::residency::{Kind, Paths, evict_cycles, load_in_order, mixed_run};
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;

#[derive(Parser)]
#[command(about = "S7: co-residency of speakrs, Parakeet, Whisper and Nemotron on one GPU")]
struct Cli {
    /// Load order, e.g. `speakrs,parakeet,whisper,nemotron`.
    #[arg(long, value_delimiter = ',', value_enum)]
    order: Vec<Kind>,
    /// speakrs models directory.
    #[arg(long)]
    speakrs_dir: Option<PathBuf>,
    /// Parakeet native models directory.
    #[arg(long)]
    parakeet_dir: Option<PathBuf>,
    /// Parakeet checkpoint.
    #[arg(long, value_enum, default_value = "v2")]
    parakeet_model: ModelArg,
    /// Scheduler `max_batch` cap ("capped batch").
    #[arg(long, default_value_t = 8)]
    parakeet_max_batch: usize,
    /// CT2 Whisper model dir (turbo, or large-v3 for the variant run).
    #[arg(long)]
    whisper_dir: Option<PathBuf>,
    /// Nemotron native dir.
    #[arg(long)]
    nemotron_dir: Option<PathBuf>,
    /// Nemotron open streams.
    #[arg(long, default_value_t = 32)]
    live_streams: usize,
    /// Mixed-run length in minutes.
    #[arg(long, default_value_t = 30.0)]
    minutes: f64,
    /// Whisper load/evict cycles.
    #[arg(long, default_value_t = 50)]
    cycles: usize,
    /// Audio to run the engines on (first recording, at least 60 s).
    #[command(flatten)]
    inputs: InputArgs,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let run = GpuRun::begin()?;
    let gpu = run.target.physical_index;
    let files = load_all(&cli.inputs.recordings()?)?;
    let audio: Arc<[f32]> = Arc::clone(&files.first().context("no input")?.samples);
    let paths = Paths {
        speakrs: cli.speakrs_dir.as_deref(),
        parakeet: cli.parakeet_dir.as_deref().map(|d| (d, cli.parakeet_model)),
        parakeet_max_batch: cli.parakeet_max_batch,
        whisper: cli.whisper_dir.as_deref(),
        nemotron: cli.nemotron_dir.as_deref().map(|d| (d, cli.live_streams)),
    };
    let mut result = SpikeResult::new(
        "S7",
        "spike-residency",
        json!({"order": format!("{:?}", cli.order),
        "minutes": cli.minutes, "cycles": cli.cycles, "parakeet_max_batch": cli.parakeet_max_batch,
        "live": cli.order.contains(&Kind::Nemotron)}),
    );
    result.pin("scriptrs", SCRIPTRS_VERSION);
    result.pin("speakrs", "=0.8.1");
    result.pin("ct2rs", spike_asr::whisper_ct2::CT2RS_VERSION);
    result
        .notes
        .push("cache-budget patch order: not run, needs the L1-I item 1 branch".to_owned());

    let (engines, loads) = load_in_order(gpu, &cli.order, &paths, &audio)?;
    let mixed = mixed_run(engines, &audio, Duration::from_secs_f64(cli.minutes * 60.0))?;
    let cycles = evict_cycles(gpu, cli.cycles, &paths, &audio)?;
    run.finish(&mut result);
    let (peak, total) = result
        .vram
        .as_ref()
        .map_or((0, 0), |v| (v.device_peak_bytes, v.device_total_bytes));
    result.metrics = json!({"loads": loads, "mixed_iterations": mixed, "evict_cycles": cycles,
        "answer": {"peak_bytes": peak, "card_bytes": total, "headroom_bytes": total.saturating_sub(peak),
            "fits": peak > 0 && peak < total}});
    write_json(&cli.result, &serde_json::to_value(&result)?)
}
