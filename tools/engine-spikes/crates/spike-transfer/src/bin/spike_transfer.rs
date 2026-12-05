//! S12: PCIe cost of audio and features, on one GPU.
//!
//! Result `metrics`:
//! - `copy_cells[]`: H2D (and D2H) throughput for pageable, pinned and pinned write-combined host
//!   buffers at the requested sizes (the plan's 64 KiB, 1 MiB, 16 MiB).
//! - `analytic_h2d_bytes_per_audio_hour` and `analytic_d2h_bytes_per_audio_hour`: formula values
//!   (PCM f32 and s16, f32 features for `--mel-bins`; segmentation posteriors, embeddings,
//!   alignment matrices) to compare against the `nsys --trace=cuda` memcpy totals that
//!   `py/nsys_memcpy_totals.py` reads. Measured numbers replace these.
//! - `frontend_cpu`: CPU seconds per audio hour of our faster-whisper-port feature extractor (the
//!   proxy for CT2's front end) over `--file`; with the `scriptrs` feature and `--parakeet-dir`,
//!   also of scriptrs' `scriptrs-scheduler-prep-*` threads (its `frontend.rs` work) while it
//!   transcribes `--file`.
//!
//! Run with `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=<n>` (never GPU 0). Wrap in `nsys profile --trace=cuda` for the
//! measured memcpy totals.

use std::path::PathBuf;

use anyhow::Result;
use clap::Parser;
use cudakit::cudarc::driver::CudaContext;
use serde_json::{Value, json};
use spike_asr_common::audio::load_wav;
use spike_asr_common::budget::{d2h_per_audio_hour, h2d_per_audio_hour};
use spike_asr_common::mel::log_mel;
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;
use spike_asr_common::sysinfo::current_thread_cpu_seconds;
use spike_transfer::copy::measure;

#[derive(Parser)]
#[command(about = "S12: H2D/D2H throughput, bytes per audio hour and front-end CPU cost")]
struct Cli {
    /// Copy sizes in bytes.
    #[arg(long, value_delimiter = ',', default_value = "65536,1048576,16777216")]
    sizes: Vec<usize>,
    /// Copies timed per cell.
    #[arg(long, default_value_t = 200)]
    copies: usize,
    /// 16 kHz mono WAV for the front-end CPU measurement (the 0.5 h ladder file).
    #[arg(long)]
    file: Option<PathBuf>,
    /// Mel bands (80, or 128 for Parakeet, large-v3 and turbo).
    #[arg(long, default_value_t = 128)]
    mel_bins: usize,
    /// Speaker slots per segmentation window (embeddings per window).
    #[arg(long, default_value_t = 3)]
    speaker_slots: usize,
    /// Alignment tokens per 30 s Whisper window (about 100 for conversational speech).
    #[arg(long, default_value_t = 100)]
    tokens_per_window: usize,
    /// Native Parakeet dir, to measure scriptrs' front-end threads (`scriptrs` feature).
    #[arg(long)]
    parakeet_dir: Option<PathBuf>,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
}

fn frontend_cpu(cli: &Cli) -> Result<Value> {
    let Some(file) = &cli.file else {
        return Ok(Value::Null);
    };
    let audio = load_wav(file)?;
    let hours = audio.duration_s() / 3600.0;
    let (cpu0, wall0) = (current_thread_cpu_seconds(), std::time::Instant::now());
    let mel = log_mel(&audio.samples, cli.mel_bins);
    let (cpu, wall) = (
        current_thread_cpu_seconds() - cpu0,
        wall0.elapsed().as_secs_f64(),
    );
    // Only the optional scriptrs leg adds keys, so the binding is mutable in that build alone.
    #[cfg_attr(not(feature = "scriptrs"), expect(unused_mut))]
    let mut out = json!({
        "audio_hours": hours,
        "ct2_proxy_mel": {"cpu_s": cpu, "wall_s": wall, "cpu_s_per_audio_hour": cpu / hours,
            "frames": mel.map(|m| m.frames)},
    });
    #[cfg(feature = "scriptrs")]
    if let Some(dir) = &cli.parakeet_dir {
        use std::sync::Arc;

        use scriptrs::{LongFormTranscriptionPipeline, SchedulerConfig};
        use spike_asr::parakeet::{ModelArg, PrecisionArg, bundle};
        use spike_asr_common::sysinfo::thread_cpu_seconds;
        let scheduler = LongFormTranscriptionPipeline::from_bundle(bundle(
            dir,
            ModelArg::V2,
            PrecisionArg::Fp16,
        ))?
        .into_scheduler(SchedulerConfig::default())?;
        scheduler.transcribe(Arc::<[f32]>::from(audio.samples.as_slice()))?;
        let prep = thread_cpu_seconds("scriptrs-scheduler-prep-");
        let driver = thread_cpu_seconds("scriptrs-scheduler");
        out["scriptrs_prep_threads"] = json!({"cpu_s": prep, "cpu_s_per_audio_hour": prep / hours,
            "all_scheduler_threads_cpu_s": driver, "note": "prep threads run frontend.rs; the driver thread launches GPU work"});
    }
    Ok(out)
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let run = GpuRun::begin()?;
    let ctx = CudaContext::new(0)?;
    let stream = ctx.new_stream()?;
    let mut cells = Vec::new();
    for size in &cli.sizes {
        cells.extend(measure(&ctx, &stream, *size, cli.copies)?);
    }
    let mut result = SpikeResult::new(
        "S12",
        "spike-transfer",
        json!({"sizes": cli.sizes, "copies": cli.copies,
        "mel_bins": cli.mel_bins}),
    );
    result.pin("cudakit", "=0.3.0");
    result.metrics = json!({
        "copy_cells": cells,
        "analytic_h2d_bytes_per_audio_hour": h2d_per_audio_hour(cli.mel_bins),
        "analytic_d2h_bytes_per_audio_hour": {
            "step_1s": d2h_per_audio_hour(1.0, cli.speaker_slots, cli.tokens_per_window),
            "step_2s": d2h_per_audio_hour(2.0, cli.speaker_slots, cli.tokens_per_window),
        },
        "frontend_cpu": frontend_cpu(&cli)?,
    });
    run.finish(&mut result);
    Ok(result.write(&cli.result)?)
}
