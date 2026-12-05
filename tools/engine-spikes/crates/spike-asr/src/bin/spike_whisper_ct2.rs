//! S3 and S9: Whisper through ct2rs/CTranslate2, word timing and LID candidates.
//!
//! Subcommands:
//! - `transcribe`: per file, the `align-port` leg (our faster-whisper feature extractor,
//!   `encode`/`generate`/`ct2rs_sys::Whisper::align`, the faster-whisper word-assembly port) and/or
//!   the `generate-segments` leg (`ct2rs::Whisper::generate_segments`). Writes
//!   `ot-parity-hyp/v1` under `--out-dir/<system>/` and an `ot-spike-result/v1` with per-stage
//!   timings, peak RSS (VRAM too on `--device cuda`) and the shared libraries mapped after load.
//!   Compare with faster-whisper 1.2.1 through `py/fw_reference.py` and `py/compare_words.py`.
//! - `lid`: Whisper `detect_language` over `--clips-dir/<lang>/*.wav`, 1 or 3 probe windows,
//!   writing `records.json` (`LidRecord`s, the shape `lid-threshold` and the SpeechBrain side share).
//! - `lid-threshold`: the lowest probability threshold with zero non-Parakeet clips routed to
//!   Parakeet, from a records file.
//!
//! CrisperWhisper and the light models are plain `--model-dir` values (operator-downloaded CT2
//! conversions; weights are never committed); `--licence-note` records the licence line.

use std::path::PathBuf;
use std::time::Instant;

use anyhow::{Context, Result};
use clap::{Parser, Subcommand, ValueEnum};
use serde_json::json;
use spike_asr::inputs::{InputArgs, write_json};
use spike_asr::sysinfo::{mapped_libraries_now, peak_rss_kib};
use spike_asr::whisper_ct2::{
    CT2RS_VERSION, ComputeArg, Ct2Whisper, DecodeOptions, DeviceArg, Timings, generate_segments_leg,
};
use spike_asr::whisper_lid::identify;
use spike_asr_common::audio::load_wav;
use spike_asr_common::hyp::Hyp;
use spike_asr_common::lid::{LidRecord, zero_wrong_route_threshold};
use spike_asr_common::mel::log_mel;
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;

#[derive(Parser)]
#[command(about = "S3/S9: Whisper via ct2rs (word timing, light models, LID)")]
struct Cli {
    #[command(subcommand)]
    mode: Mode,
}

#[derive(Clone, Copy, ValueEnum)]
enum Leg {
    AlignPort,
    GenerateSegments,
    Both,
}

#[derive(clap::Args)]
struct ModelArgs {
    /// CT2 model directory (model.bin, tokenizer.json, preprocessor_config.json).
    #[arg(long)]
    model_dir: PathBuf,
    /// Label for hypotheses and results, e.g. turbo, small, crisperwhisper.
    #[arg(long)]
    model_label: String,
    /// Execution device.
    #[arg(long, value_enum, default_value = "cuda")]
    device: DeviceArg,
    /// CTranslate2 compute type.
    #[arg(long, value_enum, default_value = "int8-float16")]
    compute_type: ComputeArg,
    /// Licence line of the weights, recorded in the result.
    #[arg(long, default_value = "")]
    licence_note: String,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
}

#[derive(Subcommand)]
enum Mode {
    /// Word timing legs over files.
    Transcribe {
        #[command(flatten)]
        model: ModelArgs,
        #[command(flatten)]
        inputs: InputArgs,
        /// Which word-timing leg(s).
        #[arg(long, value_enum, default_value = "both")]
        leg: Leg,
        /// Windows per generate call.
        #[arg(long, default_value_t = 8)]
        batch_size: usize,
        /// Beam size.
        #[arg(long, default_value_t = 5)]
        beam: usize,
        /// Language code.
        #[arg(long, default_value = "en")]
        language: String,
        /// Prompt with <|notimestamps|> (align-port leg).
        #[arg(long)]
        without_timestamps: bool,
        /// Hypothesis output directory.
        #[arg(long)]
        out_dir: PathBuf,
    },
    /// Whisper `detect_language` over a clip fixture tree.
    Lid {
        #[command(flatten)]
        model: ModelArgs,
        /// Directory of `<lang>/*.wav` (16 kHz mono).
        #[arg(long)]
        clips_dir: PathBuf,
        /// Probe windows per clip (1 or 3).
        #[arg(long, default_value_t = 1)]
        probes: usize,
        /// Where the `LidRecord` list goes.
        #[arg(long)]
        records_out: PathBuf,
    },
    /// Threshold analysis of a records file.
    LidThreshold {
        /// Records JSON.
        #[arg(long)]
        records: PathBuf,
    },
}

fn start(model: &ModelArgs) -> Result<Option<GpuRun>> {
    Ok(match model.device {
        DeviceArg::Cuda => Some(GpuRun::begin()?),
        DeviceArg::Cpu => None,
    })
}

fn finish(
    gpu: Option<GpuRun>,
    result: &mut SpikeResult,
    model: &ModelArgs,
    extra: serde_json::Value,
) -> Result<()> {
    if let Some(run) = gpu {
        run.finish(result);
    }
    result.pin("ct2rs", CT2RS_VERSION);
    result.pin("model_label", model.model_label.clone());
    result
        .notes
        .push(format!("weights licence: {}", model.licence_note));
    result.metrics["peak_rss_kib"] = json!(peak_rss_kib());
    result.metrics["mapped_libraries"] = json!(mapped_libraries_now());
    result.metrics["extra"] = extra;
    write_json(&model.result, &serde_json::to_value(&*result)?)
}

fn main() -> Result<()> {
    match Cli::parse().mode {
        Mode::Transcribe {
            model,
            inputs,
            leg,
            batch_size,
            beam,
            language,
            without_timestamps,
            out_dir,
        } => {
            let gpu = start(&model)?;
            let recs = inputs.recordings()?;
            let mut result = SpikeResult::new(
                "S3",
                "spike-whisper-ct2",
                json!({"leg": format!("{:?}", leg as u8),
                "batch_size": batch_size, "beam": beam, "language": language, "device": format!("{:?}", model.device),
                "compute_type": format!("{:?}", model.compute_type)}),
            );
            let ct2 = Ct2Whisper::load(&model.model_dir, model.device, model.compute_type)?;
            let mut files = Vec::new();
            for rec in &recs {
                let audio = load_wav(&rec.path)?;
                let meta = json!({"asr_provider": "ct2rs", "asr_model": model.model_label,
                    "compute_type": format!("{:?}", model.compute_type)});
                let mut row = json!({"id": rec.id, "audio_s": audio.duration_s()});
                if matches!(leg, Leg::AlignPort | Leg::Both) {
                    let t = Instant::now();
                    let mel = log_mel(&audio.samples, ct2.n_mels()).context("audio too short")?;
                    let mut timings = Timings {
                        mel_s: t.elapsed().as_secs_f64(),
                        ..Timings::default()
                    };
                    let started = Instant::now();
                    let words = ct2.transcribe(
                        &mel,
                        &language,
                        DecodeOptions {
                            batch: batch_size,
                            beam,
                            without_timestamps,
                        },
                        &mut timings,
                    )?;
                    let wall = started.elapsed().as_secs_f64() + timings.mel_s;
                    let system = format!("spike-ct2-{}-align-port", model.model_label);
                    Hyp::asr_only(
                        &rec.id,
                        &system,
                        meta.clone(),
                        &audio.sha256,
                        audio.duration_s(),
                        words,
                    )
                    .write_into(&out_dir.join(&system))?;
                    row["align_port"] = json!({"wall_s": wall, "rtfx": audio.duration_s() / wall, "timings": timings});
                }
                if matches!(leg, Leg::GenerateSegments | Leg::Both) {
                    let started = Instant::now();
                    let words = generate_segments_leg(
                        &model.model_dir,
                        model.device,
                        model.compute_type,
                        &audio.samples,
                        &language,
                        batch_size,
                        beam,
                    )?;
                    let wall = started.elapsed().as_secs_f64();
                    let system = format!("spike-ct2-{}-generate-segments", model.model_label);
                    Hyp::asr_only(
                        &rec.id,
                        &system,
                        meta,
                        &audio.sha256,
                        audio.duration_s(),
                        words,
                    )
                    .write_into(&out_dir.join(&system))?;
                    row["generate_segments"] = json!({"wall_s_including_model_load": wall, "rtfx": audio.duration_s() / wall});
                }
                files.push(row);
            }
            result.metrics = json!({"files": files});
            finish(gpu, &mut result, &model, json!({}))
        }
        Mode::Lid {
            model,
            clips_dir,
            probes,
            records_out,
        } => {
            let gpu = start(&model)?;
            let ct2 = Ct2Whisper::load(&model.model_dir, model.device, model.compute_type)?;
            let mut records = Vec::new();
            for lang_dir in std::fs::read_dir(&clips_dir)? {
                let lang_dir = lang_dir?.path();
                let Some(truth) = lang_dir
                    .file_name()
                    .and_then(|n| n.to_str())
                    .map(str::to_owned)
                else {
                    continue;
                };
                if !lang_dir.is_dir() {
                    continue;
                }
                for clip in std::fs::read_dir(&lang_dir)? {
                    let path = clip?.path();
                    if path.extension().and_then(|e| e.to_str()) != Some("wav") {
                        continue;
                    }
                    let audio = load_wav(&path)?;
                    let mel = log_mel(&audio.samples, ct2.n_mels()).context("clip too short")?;
                    records.push(LidRecord {
                        clip: format!(
                            "{truth}/{}",
                            path.file_name().and_then(|n| n.to_str()).unwrap_or("?")
                        ),
                        truth: truth.clone(),
                        top: identify(&ct2, &mel, probes)?,
                    });
                }
            }
            records.sort_by(|a, b| a.clip.cmp(&b.clip));
            write_json(&records_out, &serde_json::to_value(&records)?)?;
            let mut result = SpikeResult::new("S9", "spike-whisper-ct2", json!({"probes": probes}));
            result.metrics = json!({"clips": records.len(), "zero_wrong_route": zero_wrong_route_threshold(&records)});
            finish(gpu, &mut result, &model, json!({}))
        }
        Mode::LidThreshold { records } => {
            let list: Vec<LidRecord> = serde_json::from_str(&std::fs::read_to_string(&records)?)?;
            println!(
                "{}",
                serde_json::to_string_pretty(&zero_wrong_route_threshold(&list))?
            );
            Ok(())
        }
    }
}
