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
//! Real backends register in [`backend_for`]: Parakeet behind the feature `parakeet`
//! (`--backend parakeet-tdt-0_6b-v3`, with `--model-dir`: the pinned `model.safetensors` and its
//! vocabulary), Whisper behind `ct2` / `ct2-cuda`. Parakeet is loaded through L2-C's registry
//! under a VRAM governor whose budget is `--vram-budget-mb`; it needs the patched scriptrs
//! (engine/README.md, "Patched upstream crates"). `--vad silero` needs `--silero-model` (faster-whisper 1.2.1's
//! `silero_vad_v6.onnx`) and ONNX Runtime (`--ort-library` or `ORT_DYLIB_PATH`).

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use clap::{Parser, ValueEnum};
use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx_for, word_per_second};
use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, PcmRead, Segment, Submission, Task, WindowPlanner,
    WindowResult, WindowSpec, validate_words, window_channel,
};
use ot_engine_core::{Class, FairnessKey};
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
#[derive(Debug, Clone, Parser)]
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
    /// vad_min_silence_ms, vad_min_speech_ms, vad_speech_pad_ms; for Parakeet also max_batch,
    /// decoder_rows, cache_budget_mb and max_slices_in_flight.
    #[arg(long = "family-opts", value_name = "KEY=VALUE")]
    family_opts: Vec<String>,
    /// Seconds of audio made readable per step, as a decoder would.
    #[arg(long, default_value_t = 30)]
    step_s: u32,
    /// Parakeet: the directory holding `model.safetensors` and the vocabulary file.
    #[arg(long)]
    model_dir: Option<PathBuf>,
    /// Parakeet: where scriptrs' expected layout is staged as symlinks.
    #[arg(long)]
    stage_dir: Option<PathBuf>,
    /// Parakeet: the VRAM governor's budget, MB.
    #[arg(long, default_value_t = 10_000)]
    vram_budget_mb: u64,
    /// More recordings decoded at the same time as `--audio`, by the same backend, each as its
    /// own job (hypotheses go to `<out>.<n>.json`): the shared-model and fairness check.
    #[arg(long)]
    also_audio: Vec<PathBuf>,
    /// Milliseconds the `--also-audio` jobs wait before they start (the first job is then
    /// already holding the device).
    #[arg(long, default_value_t = 0)]
    also_delay_ms: u64,
    /// Parakeet: the timing offset to calibrate with, ms; default the descriptor's.
    #[arg(long)]
    timing_offset_ms: Option<i32>,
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
            // The Parakeet backend's own tuning (read when it is built).
            "max_batch" | "decoder_rows" | "cache_budget_mb" | "max_slices_in_flight" => {}
            _ => return Err(format!("unknown --family-opts key {key:?}").into()),
        }
    }
    opts.validate()?;
    Ok(opts)
}

/// The backends this binary was built with.
fn backend_for(id: &str, args: &Args) -> Result<Box<dyn AsrBackend>, BoxError> {
    // Only the Parakeet arm reads the arguments.
    #[cfg(not(feature = "parakeet"))]
    let _ = args;
    match id {
        "fake" => Ok(Box::new(FakeBackend::new(
            Arc::new(word_per_second),
            64,
            Duration::ZERO,
        ))),
        #[cfg(feature = "parakeet")]
        "parakeet-tdt-0_6b-v2" | "parakeet-tdt-0_6b-v3" => parakeet(id, args),
        other => Err(format!(
            "backend {other:?} is not built into this binary (Parakeet needs the feature \
             `parakeet`, Whisper `ct2` or `ct2-cuda`)"
        )
        .into()),
    }
}

/// Parakeet through the registry and a governor with `--vram-budget-mb` to give out.
#[cfg(feature = "parakeet")]
fn parakeet(id: &str, args: &Args) -> Result<Box<dyn AsrBackend>, BoxError> {
    use ot_engine_asr::Descriptors;
    use ot_engine_asr::parakeet::ParakeetBackend;
    use ot_engine_asr::parakeet::config::ParakeetConfig;
    use ot_engine_asr::parakeet::scriptrs_glue::{ScriptrsFactory, Version};
    use ot_engine_gpu::fake::FakeProbe;
    use ot_engine_gpu::{
        EvictingGovernor, ModelRegistry, RegistrySettings, Residency, SystemClock, VramBudget,
    };

    let mut descriptor = Descriptors::embedded()?.by_engine_id(id)?.clone();
    if let Some(offset) = args.timing_offset_ms {
        descriptor.timing_offset_ms = offset;
    }
    let model_dir = args
        .model_dir
        .clone()
        .ok_or("--model-dir is required for Parakeet")?;
    let stage_dir = args
        .stage_dir
        .clone()
        .unwrap_or_else(|| std::env::temp_dir().join("ot-parakeet-stage"));
    let version = Version::from_engine_id(id).ok_or("not a Parakeet id")?;
    let mut config = ParakeetConfig::new(model_dir, stage_dir, 1200);
    for pair in &args.family_opts {
        if let Some((key, value)) = pair.split_once('=') {
            match key {
                "max_batch" => config.scheduler.max_batch = value.parse()?,
                "decoder_rows" => config.scheduler.decoder_rows = value.parse()?,
                "cache_budget_mb" => config.scheduler.cache_budget_mb = value.parse()?,
                "max_slices_in_flight" => config.max_slices_in_flight = value.parse()?,
                _ => {}
            }
        }
    }
    let budget = VramBudget {
        vram_budget_mb: args.vram_budget_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let gib = 1u64 << 30;
    let governor = Arc::new(EvictingGovernor::new(
        budget,
        Arc::new(FakeProbe::new(64 * gib, 64 * gib)),
    )?);
    let registry = ModelRegistry::new(
        governor,
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: Duration::from_secs(60),
            load_order: Vec::new(),
        },
    );
    let factory = Arc::new(ScriptrsFactory::new(version, config.clone()));
    Ok(Box::new(ParakeetBackend::start(
        descriptor,
        config,
        registry,
        Residency::Lazy,
        factory,
    )?))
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
    run: &mut Run,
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
        match backend.submit_shared(&run.ctx, run.pcm.clone(), &run.opts, work) {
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

struct Run {
    ctx: ot_engine_core::JobCtx,
    pcm: Arc<FakePcm>,
    opts: AsrOptions,
    sink: ot_engine_asr::WindowSink,
    stream: ot_engine_asr::WindowStream,
    results: Vec<WindowResult>,
    submitted: usize,
    received: usize,
}

impl Run {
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

/// One job: the recording is scanned, planned, submitted and collected, and its hypothesis
/// written. `job` makes the job id distinct, so jobs sharing a backend are different jobs.
fn run_job(args: &Args, backend: &dyn AsrBackend, job: u128) -> Result<(), BoxError> {
    let opts = options(&args.family_opts)?;
    let samples = read_wav(&args.audio)?;
    let total = samples.len();
    #[expect(
        clippy::cast_precision_loss,
        reason = "sample counts stay far below 2^52"
    )]
    let audio_len_s = total as f64 / f64::from(SAMPLE_RATE);
    let pcm = Arc::new(FakePcm::growing(samples));
    let (ctx, _permit) = job_ctx_for(
        job,
        Class::Bulk,
        FairnessKey::default(),
        CancellationToken::new(),
    )?;
    let (sink, stream) = window_channel(64);
    let mut run = Run {
        ctx,
        pcm: Arc::clone(&pcm),
        opts,
        sink,
        stream,
        results: Vec::new(),
        submitted: 0,
        received: 0,
    };

    let began = std::time::Instant::now();
    let mut scan_time = Duration::ZERO;
    let mut planner: Box<dyn WindowPlanner> = backend.planner(&run.opts);
    let mut scan = VadScan::new(vad_model(args)?, DEFAULT_BLOCK_FRAMES);
    let step = usize::try_from(args.step_s.max(1) * SAMPLE_RATE)?;
    while !scan.is_finished() {
        pcm.advance(step);
        let scanning = std::time::Instant::now();
        scan.advance(pcm.as_ref())?;
        scan_time += scanning.elapsed();
        let windows = planner.push(scan.frames(), pcm.watermark());
        submit_all(backend, &mut run, windows)?;
    }
    let tail = planner.finish(pcm.watermark());
    submit_all(backend, &mut run, tail)?;
    while run.received < run.submitted {
        run.receive_one()?;
    }

    let wall = began.elapsed();
    let (queue_s, compute_s) = run.results.iter().fold((0.0, 0.0), |(q, c), r| {
        (q + r.stats.queue_s, c + r.stats.compute_s)
    });
    println!(
        "{}",
        json!({"audio": args.audio.display().to_string(), "wall_s": wall.as_secs_f64(), "vad_scan_s": scan_time.as_secs_f64(),
               "audio_s": audio_len_s, "rtf": audio_len_s / wall.as_secs_f64(),
               "rtf_without_vad_scan": audio_len_s / (wall - scan_time).as_secs_f64(),
               "windows": run.results.len(), "sum_queue_s": queue_s, "sum_compute_s": compute_s,
               "h2d_bytes": run.results.iter().map(|r| r.stats.h2d_bytes).sum::<u64>(),
               "d2h_bytes": run.results.iter().map(|r| r.stats.d2h_bytes).sum::<u64>()})
    );
    run.results.sort_by_key(|r| r.index);
    let segments: Vec<Segment> = run
        .results
        .into_iter()
        .flat_map(|r| r.segments.into_vec())
        .collect();
    validate_words(&segments, audio_len_s)?;
    let doc = hypothesis(args, backend, &segments, audio_len_s)?;
    std::fs::write(&args.out, serde_json::to_string_pretty(&doc)? + "\n")?;
    println!(
        "{}: {} windows, {} words",
        args.out.display(),
        run.submitted,
        doc["words"].as_array().map_or(0, Vec::len)
    );
    Ok(())
}

fn main() -> Result<(), BoxError> {
    let args = Args::parse();
    let backend: Arc<dyn AsrBackend> = Arc::from(backend_for(&args.backend, &args)?);
    std::thread::scope(|s| {
        let mut jobs =
            vec![s.spawn(|| run_job(&args, backend.as_ref(), 1).map_err(|e| e.to_string()))];
        for (i, audio) in args.also_audio.iter().enumerate() {
            let mut also = args.clone();
            also.audio = audio.clone();
            also.recording_id = None;
            also.out = PathBuf::from(format!("{}.{}.json", args.out.display(), i + 1));
            let backend = Arc::clone(&backend);
            let delay = Duration::from_millis(args.also_delay_ms);
            jobs.push(s.spawn(move || {
                std::thread::sleep(delay);
                run_job(&also, backend.as_ref(), 2 + i as u128).map_err(|e| e.to_string())
            }));
        }
        for job in jobs {
            job.join()
                .map_err(|_| "a job thread panicked".to_owned())??;
        }
        Ok(())
    })
}
