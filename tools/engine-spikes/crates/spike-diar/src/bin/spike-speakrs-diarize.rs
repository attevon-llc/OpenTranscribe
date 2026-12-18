//! S1: speakrs diarization speed, VRAM and DER inputs on one card.
//!
//! Runs speakrs over a parity manifest (`docs/results/benchmark-corpus/parity_*.json`) and writes, per
//! recording, `<id>.rttm`, `<id>.centroids.json` and an `ot-parity-hyp/v1` file `<id>.json` for
//! `scripts/bench/score_diar_parity.py`, plus one `ot-spike/v1` run record `S1-<mode>-<math>-b<N>.json`
//! whose `data` is `spike_diar::diarize::DiarizeData`.
//!
//! `--batch-files 1` runs `run_inference_only` then `finish_post_inference` per file, giving the
//! inference/clustering split (and, with the `stage-timings` feature, segmentation and embedding
//! time). `--batch-files N` above 1 hands N files at a time to
//! `OwnedDiarizationPipeline::run_batch_stream`, which overlaps one file's embedding with the
//! next file's segmentation and clusters on a worker thread.
//!
//! The target card comes from `CUDA_VISIBLE_DEVICES` (one integer) with
//! `CUDA_DEVICE_ORDER=PCI_BUS_ID`; see `spike_common::gpu`.

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use clap::Parser;
use speakrs::{DiarizationResult, OwnedBatchInput, OwnedDiarizationPipeline};
use spike_common::gpu::GpuTarget;
use spike_common::manifest::{Manifest, Recording};
use spike_common::result::RunRecord;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, SpikeError, wav};
use spike_diar::cli::{MathArg, ModeArg};
use spike_diar::diarize::{DiarizeData, FileTiming, GroupTiming, groups, real_time_factor};
use spike_diar::engine::{self, EngineConfig, OutputSink};
use spike_diar::hyp::SystemMeta;

/// S1: speakrs diarization speed, VRAM and DER inputs.
#[derive(Debug, Parser)]
#[command(version, about)]
struct Args {
    /// Parity manifest (`parity_ami_test16.json`, `parity_icsi_s8.json`, `parity_ladder.json`).
    #[arg(long)]
    corpus_file: PathBuf,
    /// Directory the manifest's `filename` paths are relative to.
    #[arg(long)]
    audio_dir: PathBuf,
    /// Output directory (RTTMs, centroids, hypotheses, run record).
    #[arg(long)]
    out_dir: PathBuf,
    /// speakrs CUDA mode.
    #[arg(long, value_enum, default_value_t = ModeArg::Cuda)]
    mode: ModeArg,
    /// Embedding arithmetic (speakrs' own default is TF32).
    #[arg(long, value_enum, default_value_t = MathArg::Tf32)]
    math: MathArg,
    /// Segmentation arithmetic (FP32 unless you are measuring TF32 on purpose).
    #[arg(long, value_enum, default_value_t = MathArg::Fp32)]
    seg_math: MathArg,
    /// Files per `run_batch_stream` call; 1 runs each file alone.
    #[arg(long, default_value_t = 1)]
    batch_files: usize,
    /// Local speakrs model directory; omit to download `avencera/speakrs-models`.
    #[arg(long)]
    models_dir: Option<PathBuf>,
    /// Run only the first N recordings (smoke runs).
    #[arg(long)]
    limit: Option<usize>,
}

fn main() -> ExitCode {
    match run(&Args::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("spike-speakrs-diarize: {error}");
            ExitCode::FAILURE
        }
    }
}

fn run(args: &Args) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let mut manifest = Manifest::load(&args.corpus_file)?;
    if let Some(limit) = args.limit {
        manifest.files.truncate(limit);
    }
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;

    let config = EngineConfig {
        mode: args.mode,
        segmentation_math: args.seg_math,
        embedding_math: args.math,
        models_dir: args.models_dir.clone(),
    };
    let loading = Instant::now();
    let mut pipeline = engine::build_pipeline(&config)?;
    let load_s = loading.elapsed().as_secs_f64();

    let system = format!("speakrs-{}-{}", args.mode.label(), args.math.label());
    let meta = SystemMeta {
        diarization_provider: "speakrs",
        diarization_version: "0.8.1",
        mode: args.mode.label().to_owned(),
        segmentation_math: args.seg_math.label().to_owned(),
        embedding_math: args.math.label().to_owned(),
    };
    let sink = OutputSink {
        dir: &args.out_dir,
        system: &system,
        meta: &meta,
    };

    let (files, group_timings) = if args.batch_files <= 1 {
        run_single(&mut pipeline, &manifest.files, &args.audio_dir, &sink)?
    } else {
        let timings = run_batched(&mut pipeline, &manifest.files, args, &sink)?;
        (Vec::new(), timings)
    };
    let vram = sampler.finish()?;

    let total_audio_s: f64 = group_timings.iter().map(|g| g.audio_s).sum();
    let total_wall_s: f64 = group_timings.iter().map(|g| g.wall_s).sum();
    let data = DiarizeData {
        mode: args.mode.label().to_owned(),
        segmentation_math: args.seg_math.label().to_owned(),
        embedding_math: args.math.label().to_owned(),
        batch_files: args.batch_files,
        load_s,
        tune_file: std::env::var("SPEAKRS_CUDA_TUNE_FILE").ok(),
        files,
        groups: group_timings,
        total_audio_s,
        total_wall_s,
        total_rt_factor: real_time_factor(total_audio_s, total_wall_s),
    };
    let name = format!(
        "S1-{}-{}-b{}.json",
        args.mode.label(),
        args.math.label(),
        args.batch_files
    );
    RunRecord::new("S1", "spike-speakrs-diarize", data)
        .with_gpu(target, vram)
        .write_json(&args.out_dir.join(name))
}

fn run_single(
    pipeline: &mut OwnedDiarizationPipeline,
    recordings: &[Recording],
    audio_dir: &Path,
    sink: &OutputSink<'_>,
) -> Result<(Vec<FileTiming>, Vec<GroupTiming>)> {
    let config = pipeline.pipeline_config();
    let (mut files, mut groups) = (Vec::new(), Vec::new());
    for recording in recordings {
        let started = Instant::now();
        let audio = wav::read_mono_16k(&recording.audio_path(audio_dir))?;
        let decode_s = started.elapsed().as_secs_f64();
        let audio_s = audio.len() as f64 / f64::from(wav::SAMPLE_RATE);

        let inferring = Instant::now();
        let artifacts = pipeline
            .run_inference_only(&audio)
            .map_err(|e| SpikeError::engine(format!("inference {}", recording.recording_id), e))?;
        let inference_s = inferring.elapsed().as_secs_f64();
        let (segmentation_s, embedding_s) = engine::stage_times(&artifacts);

        let posting = Instant::now();
        let result = pipeline
            .finish_post_inference(artifacts, &config)
            .map_err(|e| SpikeError::engine(format!("clustering {}", recording.recording_id), e))?;
        let post_s = posting.elapsed().as_secs_f64();
        let total_s = started.elapsed().as_secs_f64();

        sink.write(recording, &result)?;
        let stages = (segmentation_s, embedding_s);
        files.push(file_timing(
            recording,
            &result,
            audio_s,
            [decode_s, inference_s, post_s, total_s],
            stages,
        ));
        groups.push(GroupTiming {
            recording_ids: vec![recording.recording_id.clone()],
            audio_s,
            wall_s: total_s,
            rt_factor: real_time_factor(audio_s, total_s),
        });
    }
    Ok((files, groups))
}

fn file_timing(
    recording: &Recording,
    result: &DiarizationResult,
    audio_s: f64,
    [decode_s, inference_s, post_s, total_s]: [f64; 4],
    (segmentation_s, embedding_s): (Option<f64>, Option<f64>),
) -> FileTiming {
    let speakers: std::collections::BTreeSet<&str> =
        result.segments.iter().map(|s| s.speaker.as_str()).collect();
    FileTiming {
        recording_id: recording.recording_id.clone(),
        audio_s,
        decode_s,
        inference_s,
        post_s,
        segmentation_s,
        embedding_s,
        total_s,
        rt_factor: real_time_factor(audio_s, inference_s + post_s),
        n_speakers: speakers.len(),
        n_turns: result.segments.len(),
    }
}

fn run_batched(
    pipeline: &mut OwnedDiarizationPipeline,
    recordings: &[Recording],
    args: &Args,
    sink: &OutputSink<'_>,
) -> Result<Vec<GroupTiming>> {
    let mut timings = Vec::new();
    for group in groups(recordings, args.batch_files) {
        let started = Instant::now();
        let inputs = group.iter().map(|recording| {
            wav::read_mono_16k(&recording.audio_path(&args.audio_dir)).map(|audio| {
                OwnedBatchInput {
                    audio,
                    file_id: recording.recording_id.clone(),
                }
            })
        });
        let outputs = pipeline
            .run_batch_stream(inputs)
            .map_err(|e| SpikeError::engine("run_batch_stream", e))?;
        let wall_s = started.elapsed().as_secs_f64();
        let mut audio_s = 0.0;
        for output in &outputs {
            audio_s += output.audio_secs;
            let recording = group
                .iter()
                .find(|r| r.recording_id == output.file_id)
                .ok_or_else(|| SpikeError::Invalid(format!("unknown output {}", output.file_id)))?;
            sink.write(recording, &output.result)?;
        }
        timings.push(GroupTiming {
            recording_ids: outputs.iter().map(|o| o.file_id.clone()).collect(),
            audio_s,
            wall_s,
            rt_factor: real_time_factor(audio_s, wall_s),
        });
    }
    Ok(timings)
}
