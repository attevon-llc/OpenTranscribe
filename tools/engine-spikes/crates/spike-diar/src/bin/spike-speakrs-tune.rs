//! S1: run speakrs' CUDA kernel tuner on the target card and save the tune file.
//!
//! Wraps the library tuner (`speakrs::inference::cuda::{tune_cuda, CudaTuneOptions}`), which is
//! the same code as `speakrs cuda tune`: warm-up, alternating candidate order, median CUDA-event
//! times, a tune file keyed on device, driver, library versions and speakrs version. A tune file
//! applies only to the speakrs version and CUDA feature that wrote it, so run this binary from
//! the same build as `spike-speakrs-diarize`. Run it with the card otherwise idle.
//!
//! Writes the tune file to `--output` (set `SPEAKRS_CUDA_TUNE_FILE` to that path when running
//! the diarize spike) and an `ot-spike/v1` record next to it listing every candidate's median.

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use serde::Serialize;
use speakrs::inference::cuda::{CudaTuneOptions, tune_cuda};
use spike_common::gpu::GpuTarget;
use spike_common::result::RunRecord;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, SpikeError};
use spike_diar::cli::MathArg;
use spike_diar::engine::cuda_math;

/// S1: speakrs CUDA tuner.
#[derive(Debug, Parser)]
#[command(version, about)]
struct Args {
    /// Directory holding `segmentation-3.0.safetensors` and `wespeaker-multimask-tail.safetensors`.
    #[arg(long)]
    models_dir: PathBuf,
    /// Tune file to write, for example `docs/benchmark-results/v080/spikes/S1-tune-3080ti.json`.
    #[arg(long)]
    output: PathBuf,
    /// Segmentation arithmetic; must match the pipeline that will use the file.
    #[arg(long, value_enum, default_value_t = MathArg::Fp32)]
    seg_math: MathArg,
    /// Embedding arithmetic; must match the pipeline that will use the file.
    #[arg(long, value_enum, default_value_t = MathArg::Tf32)]
    math: MathArg,
    /// Also time the cuDNN/cuBLAS library (needs a `cuda` build).
    #[arg(long)]
    include_library: bool,
    /// Measure and print without writing the tune file.
    #[arg(long)]
    dry_run: bool,
}

#[derive(Debug, Serialize)]
struct TuneData {
    device: String,
    tune_file: String,
    written: bool,
    rows: Vec<TuneRow>,
}

#[derive(Debug, Serialize)]
struct TuneRow {
    boundary: String,
    batch: usize,
    selected: String,
    candidates: Vec<(String, f64)>,
}

fn main() -> ExitCode {
    match run(&Args::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("spike-speakrs-tune: {error}");
            ExitCode::FAILURE
        }
    }
}

fn run(args: &Args) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
    let options = CudaTuneOptions {
        model_dir: args.models_dir.clone(),
        output_path: Some(args.output.clone()),
        // The target is the only card the process can see, so it is CUDA ordinal 0.
        device: 0,
        dry_run: args.dry_run,
        include_library: args.include_library,
        segmentation_math: cuda_math(args.seg_math),
        embedding_math: cuda_math(args.math),
    };
    let report = tune_cuda(&options).map_err(|e| SpikeError::engine("speakrs cuda tune", e))?;
    let vram = sampler.finish()?;
    let data = TuneData {
        device: report.device,
        tune_file: report.path.display().to_string(),
        written: report.written,
        rows: report
            .rows
            .into_iter()
            .map(|row| TuneRow {
                boundary: row.boundary,
                batch: row.batch,
                selected: row.selected,
                candidates: row
                    .candidates
                    .into_iter()
                    .map(|c| (c.candidate, c.median_ms))
                    .collect(),
            })
            .collect(),
    };
    let record_path = args.output.with_extension("record.json");
    RunRecord::new("S1", "spike-speakrs-tune", data)
        .with_gpu(target, vram)
        .write_json(&record_path)
}
