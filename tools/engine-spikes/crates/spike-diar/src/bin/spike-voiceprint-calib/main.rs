//! S10: voiceprint calibration and GEMM lookup cost.
//!
//! From the AMI recordings of a manifest it builds per-participant windows of 1.5 s, 3 s and 5 s
//! (AMI participant ids are global across meetings), embeds them with speakrs using the v4
//! tiling rule, and reports for each window length the same-speaker cross-meeting and
//! different-speaker cosine distributions, the equal error rate and the threshold (tau) at false
//! accept rates of 1%, 0.1% and 0.01%. It then compares an FP32 index with an FP16 one (largest
//! score difference, and how many pairs change band) and times a cuBLASLt GEMM top-2 lookup over
//! 1k, 10k and 100k synthetic FP16 profiles for 1, 8 and 32 queries.
//!
//! The target card comes from `CUDA_VISIBLE_DEVICES` (one integer, not 0) with
//! `CUDA_DEVICE_ORDER=PCI_BUS_ID`.

mod gemm;

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use serde::Serialize;
use spike_common::gpu::GpuTarget;
use spike_common::manifest::Manifest;
use spike_common::result::RunRecord;
use spike_common::stats::Summary;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, SpikeError, rttm, wav};
use spike_diar::calib::{
    Eer, Embedded, Fp16Effect, TauAtFar, equal_error_rate, fp16_effect, pair_scores, tau_at_far,
};
use spike_diar::cli::{MathArg, ModeArg};
use spike_diar::embed;
use spike_diar::windows::speaker_windows;

use crate::gemm::{GemmBench, GemmRow};

/// FAR targets of the plan, in the order the bands use them (Low, Medium, High).
const FAR_TARGETS: [f64; 3] = [0.01, 0.001, 0.0001];

/// S10: voiceprint calibration and GEMM lookup.
#[derive(Debug, Parser)]
#[command(version, about)]
struct Args {
    /// Parity manifest with `reference_rttm` (`parity_full.json`).
    #[arg(long)]
    corpus_file: PathBuf,
    /// Directory the manifest paths are relative to.
    #[arg(long)]
    audio_dir: PathBuf,
    /// Output directory for `S10.json`.
    #[arg(long)]
    out_dir: PathBuf,
    /// Keep only this corpus (`dataset` field of the manifest).
    #[arg(long, default_value = "ami")]
    dataset: String,
    /// Window lengths in seconds.
    #[arg(long, value_delimiter = ',', default_values_t = [1.5, 3.0, 5.0])]
    lengths: Vec<f64>,
    /// Windows per speaker per meeting.
    #[arg(long, default_value_t = 4)]
    per_speaker: usize,
    /// Cap on different-speaker pairs scored per length (even-stride sample above it).
    #[arg(long, default_value_t = 2_000_000)]
    max_diff_pairs: usize,
    /// Vectors of the 3 s set used for the FP16 comparison (all pairs among them).
    #[arg(long, default_value_t = 1500)]
    fp16_vectors: usize,
    /// Indexed profile counts for the GEMM benchmark.
    #[arg(long, value_delimiter = ',', default_values_t = [1_000, 10_000, 100_000])]
    profile_counts: Vec<usize>,
    /// Queries per lookup for the GEMM benchmark.
    #[arg(long, value_delimiter = ',', default_values_t = [1, 8, 32])]
    query_counts: Vec<usize>,
    /// Timed iterations per GEMM cell.
    #[arg(long, default_value_t = 200)]
    iterations: usize,
    /// Skip the GEMM benchmark.
    #[arg(long)]
    skip_gemm: bool,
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
struct LengthResult {
    window_s: f64,
    windows: usize,
    speakers: usize,
    same_pairs: usize,
    diff_pairs: usize,
    same: Option<Summary>,
    diff: Option<Summary>,
    eer: Option<Eer>,
    tau_at_far: Vec<TauAtFar>,
    /// A FAR of 0.01% needs at least 10 000 different-speaker pairs to be measured at all.
    far_0_01_pct_resolvable: bool,
}

#[derive(Debug, Serialize)]
struct S10Data {
    dataset: String,
    meetings: usize,
    lengths: Vec<LengthResult>,
    /// FP16 against FP32 on the 3 s vectors, bands from that length's taus.
    fp16_vs_fp32: Option<Fp16Effect>,
    gemm: Vec<GemmRow>,
}

fn main() -> ExitCode {
    match run(&Args::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("spike-voiceprint-calib: {error}");
            ExitCode::FAILURE
        }
    }
}

fn run(args: &Args) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
    let bundle = embed::model_bundle(args.models_dir.as_deref(), args.speakrs_mode)?;
    let mut model = embed::embedding_model(&bundle, args.speakrs_mode, args.math)?;

    let manifest = Manifest::load(&args.corpus_file)?;
    let recordings: Vec<_> = manifest
        .files
        .iter()
        .filter(|r| r.dataset.as_deref() == Some(args.dataset.as_str()))
        .collect();
    let mut by_length: Vec<Vec<Embedded>> = vec![Vec::new(); args.lengths.len()];
    for recording in &recordings {
        let rttm_path = recording.rttm_path(&args.audio_dir).ok_or_else(|| {
            SpikeError::Invalid(format!("{} has no reference_rttm", recording.recording_id))
        })?;
        let text = std::fs::read_to_string(&rttm_path).map_err(|source| SpikeError::Io {
            op: "read",
            path: rttm_path.clone(),
            source,
        })?;
        let turns = rttm::parse(&text)?;
        let audio = wav::read_mono_16k(&recording.audio_path(&args.audio_dir))?;
        for (slot, &length) in by_length.iter_mut().zip(&args.lengths) {
            for window in speaker_windows(&turns, length, args.per_speaker) {
                let clip = wav::slice_seconds(&audio, window.start, window.end);
                slot.push(Embedded {
                    speaker: window.speaker,
                    meeting: recording.recording_id.clone(),
                    vector: embed::embed_tiled(&mut model, clip)?,
                });
            }
        }
    }

    let lengths: Vec<LengthResult> = args
        .lengths
        .iter()
        .zip(&by_length)
        .map(|(&window_s, items)| length_result(window_s, items, args.max_diff_pairs))
        .collect();
    let fp16 = fp16_comparison(args, &by_length, &lengths);
    let gemm = if args.skip_gemm {
        Vec::new()
    } else {
        run_gemm(args)?
    };
    let vram = sampler.finish()?;

    let data = S10Data {
        dataset: args.dataset.clone(),
        meetings: recordings.len(),
        lengths,
        fp16_vs_fp32: fp16,
        gemm,
    };
    RunRecord::new("S10", "spike-voiceprint-calib", data)
        .with_gpu(target, vram)
        .write_json(&args.out_dir.join("S10.json"))
}

fn length_result(window_s: f64, items: &[Embedded], max_diff: usize) -> LengthResult {
    let scores = pair_scores(items, max_diff);
    let speakers: std::collections::BTreeSet<&str> =
        items.iter().map(|i| i.speaker.as_str()).collect();
    LengthResult {
        window_s,
        windows: items.len(),
        speakers: speakers.len(),
        same_pairs: scores.same.len(),
        diff_pairs: scores.diff.len(),
        same: Summary::of(&scores.same),
        diff: Summary::of(&scores.diff),
        eer: equal_error_rate(&scores.same, &scores.diff),
        tau_at_far: FAR_TARGETS
            .iter()
            .filter_map(|&far| tau_at_far(&scores.same, &scores.diff, far))
            .collect(),
        far_0_01_pct_resolvable: scores.diff.len() >= 10_000,
    }
}

fn fp16_comparison(
    args: &Args,
    by_length: &[Vec<Embedded>],
    lengths: &[LengthResult],
) -> Option<Fp16Effect> {
    let index = args.lengths.iter().position(|l| (l - 3.0).abs() < 1e-9)?;
    let taus: Vec<f64> = lengths[index].tau_at_far.iter().map(|t| t.tau).collect();
    let taus: [f64; 3] = taus.try_into().ok()?;
    let vectors: Vec<Vec<f32>> = by_length[index]
        .iter()
        .take(args.fp16_vectors)
        .map(|i| i.vector.clone())
        .collect();
    Some(fp16_effect(&vectors, taus))
}

fn run_gemm(args: &Args) -> Result<Vec<GemmRow>> {
    let bench = GemmBench::open()?;
    let mut rows = Vec::new();
    for &profiles in &args.profile_counts {
        for &queries in &args.query_counts {
            rows.push(bench.run(profiles, queries, args.iterations)?);
        }
    }
    Ok(rows)
}
