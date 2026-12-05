//! One ASR backend on one 16 kHz WAV, written as an `ot-parity-hyp/v1` hypothesis, so a model
//! family can be scored against the baseline (`scripts/score_asr_parity.py`) before the job
//! service exists.
//!
//! The file goes through the same stages a job does: it is exposed through a growing
//! [`FakePcm`], scanned by the VAD block by block, planned into windows as the scan passes them,
//! submitted to the backend, and every result passes `validate_words` again over the whole file.
//!
//! ```text
//! cargo run -p ot-engine-asr --example asr_file --features test-fakes -- \
//!     --backend fake --vad energy --audio backend/tests/fixtures/media/sample_short.wav \
//!     --out /tmp/sample_short.hyp.json
//! ```
//!
//! Real backends register in [`backend_for`]: Parakeet behind the feature `parakeet`, Whisper
//! behind `ct2` / `ct2-cuda`. `--vad silero` needs `--silero-model` (faster-whisper 1.2.1's
//! `silero_vad_v6.onnx`) and ONNX Runtime (`--ort-library` or `ORT_DYLIB_PATH`).

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use clap::{Parser, ValueEnum};
use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx, word_per_second};
use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, PcmRead, PcmSource, Segment, Submission, Task, WindowPlanner,
    WindowResult, WindowSpec, validate_words, window_channel,
};
use ot_engine_vad::silero::{SileroOptions, SileroV6};
use ot_engine_vad::testing::EnergyVad;
use ot_engine_vad::{DEFAULT_BLOCK_FRAMES, SAMPLE_RATE, VadModel, VadScan};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio_util::sync::CancellationToken;

type BoxError = Box<dyn std::error::Error>;

/// How the speech probabilities are computed.
#[derive(Debug, Clone, Copy, ValueEnum)]
enum Vad {
    /// Silero v6 on ONNX Runtime, the engine's VAD.
    Silero,
    /// A frame-energy stand-in that needs no model; for the fake backend only.
    Energy,
}

/// Run one ASR backend over one file and write an `ot-parity-hyp/v1` hypothesis.
#[derive(Debug, Parser)]
struct Args {
    /// `fake`, or a model's engine_id (see engine/config/models.gen.json).
    #[arg(long)]
    backend: String,
    /// 16 kHz mono 16-bit PCM WAV.
    #[arg(long)]
    audio: PathBuf,
    /// Where the hypothesis JSON is written.
    #[arg(long)]
    out: PathBuf,
    /// The VAD that feeds the planner.
    #[arg(long, value_enum, default_value_t = Vad::Silero)]
    vad: Vad,
    /// silero_vad_v6.onnx (for `--vad silero`).
    #[arg(long)]
    silero_model: Option<PathBuf>,
    /// libonnxruntime; default `ORT_DYLIB_PATH`, then the loader path.
    #[arg(long)]
    ort_library: Option<PathBuf>,
    /// The hypothesis's recording_id; default the file stem.
    #[arg(long)]
    recording_id: Option<String>,
    /// Request options as key=value: language, task, beam, vad, vad_threshold,
    /// vad_min_silence_ms, vad_min_speech_ms, vad_speech_pad_ms.
    #[arg(long = "family-opts", value_name = "KEY=VALUE")]
    family_opts: Vec<String>,
    /// Seconds of audio made readable per step, as a decoder would.
    #[arg(long, default_value_t = 30)]
    step_s: u32,
}

fn options(pairs: &[String]) -> Result<AsrOptions, BoxError> {
    let mut opts = AsrOptions::default();
    for pair in pairs {
        let (key, value) = pair
            .split_once('=')
            .ok_or_else(|| format!("--family-opts {pair:?} is not KEY=VALUE"))?;
        match key {
            "language" => opts.language = Some(value.to_owned()),
            "task" => {
                opts.task = match value {
                    "transcribe" => Task::Transcribe,
                    "translate" => Task::Translate,
                    _ => return Err(format!("task {value:?}").into()),
                }
            }
            "beam" => opts.beam = value.parse()?,
            "vad" => opts.vad.enabled = value.parse()?,
            "vad_threshold" => opts.vad.threshold = value.parse()?,
            "vad_min_silence_ms" => opts.vad.min_silence_ms = value.parse()?,
            "vad_min_speech_ms" => opts.vad.min_speech_ms = value.parse()?,
            "vad_speech_pad_ms" => opts.vad.speech_pad_ms = value.parse()?,
            _ => return Err(format!("unknown --family-opts key {key:?}").into()),
        }
    }
    opts.validate()?;
    Ok(opts)
}

/// The backends this binary was built with.
fn backend_for(id: &str) -> Result<Box<dyn AsrBackend>, BoxError> {
    match id {
        "fake" => Ok(Box::new(FakeBackend::new(
            Arc::new(word_per_second),
            64,
            Duration::ZERO,
        ))),
        other => Err(format!(
            "backend {other:?} is not built into this binary (Parakeet needs the feature \
             `parakeet`, Whisper `ct2` or `ct2-cuda`)"
        )
        .into()),
    }
}

fn read_wav(path: &Path) -> Result<Vec<f32>, BoxError> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if spec.sample_rate != SAMPLE_RATE || spec.channels != 1 || spec.bits_per_sample != 16 {
        return Err(format!(
            "{}: need 16 kHz mono 16-bit PCM, got {spec:?}",
            path.display()
        )
        .into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|x| f32::from(x) / 32768.0))
        .collect::<Result<_, _>>()?)
}

fn vad_model(args: &Args) -> Result<Box<dyn VadModel>, BoxError> {
    match args.vad {
        Vad::Energy => Ok(Box::new(EnergyVad::new(0.05))),
        Vad::Silero => {
            let path = args
                .silero_model
                .as_deref()
                .ok_or("--vad silero needs --silero-model")?;
            let opts = SileroOptions {
                ort_library: args.ort_library.clone(),
                ..SileroOptions::default()
            };
            Ok(Box::new(SileroV6::load(path, &opts)?))
        }
    }
}

/// Submits `windows`, waiting out `Busy` by collecting results that are already done.
fn submit_all(
    backend: &dyn AsrBackend,
    run: &mut Run<'_>,
    windows: Vec<WindowSpec>,
) -> Result<(), BoxError> {
    if windows.is_empty() {
        return Ok(());
    }
    let mut pending = windows;
    loop {
        let work = Submission {
            windows: pending.clone(),
            sink: run.sink.clone(),
        };
        match backend.submit(&run.ctx, PcmSource::Host(run.pcm), &run.opts, work) {
            Ok(()) => {
                run.submitted += pending.len();
                return Ok(());
            }
            Err(AsrError::Busy { .. }) if run.received < run.submitted => run.receive_one()?,
            Err(AsrError::Busy { .. }) if pending.len() > 1 => {
                let rest = pending.split_off(pending.len() / 2);
                submit_all(backend, run, pending)?;
                pending = rest;
            }
            Err(e) => return Err(e.into()),
        }
    }
}

struct Run<'a> {
    ctx: ot_engine_core::JobCtx,
    pcm: &'a FakePcm,
    opts: AsrOptions,
    sink: ot_engine_asr::WindowSink,
    stream: ot_engine_asr::WindowStream,
    results: Vec<WindowResult>,
    submitted: usize,
    received: usize,
}

impl Run<'_> {
    fn receive_one(&mut self) -> Result<(), BoxError> {
        let outcome = self
            .stream
            .blocking_recv()
            .ok_or("the backend dropped its results")?;
        self.received += 1;
        self.results.push(outcome?);
        Ok(())
    }
}

fn hypothesis(
    args: &Args,
    backend: &dyn AsrBackend,
    segments: &[Segment],
    audio_len_s: f64,
) -> Result<Value, BoxError> {
    let words: Vec<Value> = segments
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| {
            json!({"w": w.text.trim(), "start": w.start_s, "end": w.end_s, "speaker": null,
                   "p": w.probability})
        })
        .collect();
    let d = backend.descriptor();
    let recording_id = match &args.recording_id {
        Some(id) => id.clone(),
        None => args
            .audio
            .file_stem()
            .and_then(|s| s.to_str())
            .ok_or("--audio has no file name")?
            .to_owned(),
    };
    let audio_sha256: String = Sha256::digest(std::fs::read(&args.audio)?)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    Ok(json!({
        "schema": "ot-parity-hyp/v1",
        "recording_id": recording_id,
        "system": format!("ot-engine-asr/{}", d.engine_id),
        "system_meta": {
            "engine_version": env!("CARGO_PKG_VERSION"),
            "asr_provider": "ot-engine",
            "asr_model": d.engine_id,
            "catalog_id": d.catalog_id,
            "vad": format!("{:?}", args.vad).to_lowercase(),
            "diarization_provider": null,
        },
        "audio_sha256": audio_sha256,
        "duration_s": audio_len_s,
        "words": words,
        "turns": [],
    }))
}

fn main() -> Result<(), BoxError> {
    let args = Args::parse();
    let opts = options(&args.family_opts)?;
    let backend = backend_for(&args.backend)?;
    let samples = read_wav(&args.audio)?;
    let total = samples.len();
    #[expect(
        clippy::cast_precision_loss,
        reason = "sample counts stay far below 2^52"
    )]
    let audio_len_s = total as f64 / f64::from(SAMPLE_RATE);
    let pcm = FakePcm::growing(samples);
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let (sink, stream) = window_channel(64);
    let mut run = Run {
        ctx,
        pcm: &pcm,
        opts,
        sink,
        stream,
        results: Vec::new(),
        submitted: 0,
        received: 0,
    };

    let mut planner: Box<dyn WindowPlanner> = backend.planner(&run.opts);
    let mut scan = VadScan::new(vad_model(&args)?, DEFAULT_BLOCK_FRAMES);
    let step = usize::try_from(args.step_s.max(1) * SAMPLE_RATE)?;
    while !scan.is_finished() {
        pcm.advance(step);
        scan.advance(&pcm)?;
        let windows = planner.push(scan.frames(), pcm.watermark());
        submit_all(backend.as_ref(), &mut run, windows)?;
    }
    let tail = planner.finish(pcm.watermark());
    submit_all(backend.as_ref(), &mut run, tail)?;
    while run.received < run.submitted {
        run.receive_one()?;
    }

    run.results.sort_by_key(|r| r.index);
    let segments: Vec<Segment> = run
        .results
        .into_iter()
        .flat_map(|r| r.segments.into_vec())
        .collect();
    validate_words(&segments, audio_len_s)?;
    let doc = hypothesis(&args, backend.as_ref(), &segments, audio_len_s)?;
    std::fs::write(&args.out, serde_json::to_string_pretty(&doc)? + "\n")?;
    println!(
        "{}: {} windows, {} words",
        args.out.display(),
        run.submitted,
        doc["words"].as_array().map_or(0, Vec::len)
    );
    Ok(())
}
