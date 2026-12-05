//! S5: speakrs, scriptrs (Parakeet v2) and, optionally, CTranslate2 Whisper in one process on one
//! card.
//!
//! Records, in one `ot-spike/v1` result (`S5.json`):
//!
//! * the source-reading findings (shared primary context, ordinal-0 engines, no stream priority
//!   in cudakit) with their citations;
//! * whether two independent opens of the card share a context, and the stream priority range;
//! * a `/proc/self/maps` snapshot of the CUDA libraries after each load stage, and whether
//!   cuBLAS and cuBLASLt come from one directory;
//! * each engine's wall time alone (median of `--repeats`) and both together on the same audio,
//!   as slowdown and overlap;
//! * with the `ct2` feature and `--ct2-model-dir`: CTranslate2 Whisper loaded before or after the
//!   cudakit engines (`--ct2-first`), its allocator settings, and a `--mixed-load-s` soak of all
//!   three with VRAM sampled per minute.
//!
//! It prints the `nsys` command and the SQL query that count CUDA contexts and show kernel overlap
//! on the timeline; the coordinator runs them. The card comes from `CUDA_VISIBLE_DEVICES` (one
//! integer, not 0) with `CUDA_DEVICE_ORDER=PCI_BUS_ID`.

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use serde::Serialize;
use spike_common::gpu::GpuTarget;
use spike_common::result::RunRecord;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, wav};
use spike_coresidency::contention::{Contention, contention, median};
use spike_coresidency::engines::{self, ModelDirs};
use spike_coresidency::findings::{FINDINGS, Finding};
use spike_coresidency::maps::{self, MappedLib};
use spike_coresidency::mixed::MixedLoad;
use spike_coresidency::probe::{ContextProbe, probe_context};
use spike_diar::engine::Diarizer;

/// S5: co-residency of the CUDA engines in one process.
#[derive(Debug, Parser)]
#[command(version, about)]
struct Args {
    /// 16 kHz mono WAV used by every engine.
    #[arg(long)]
    audio: PathBuf,
    /// Output directory for `S5.json`.
    #[arg(long)]
    out_dir: PathBuf,
    /// Use only the first N seconds of the audio.
    #[arg(long, default_value_t = 600.0)]
    max_audio_s: f64,
    /// Runs per measurement; the median is reported.
    #[arg(long, default_value_t = 3)]
    repeats: usize,
    /// Local speakrs model directory; omit to download.
    #[arg(long)]
    speakrs_models_dir: Option<PathBuf>,
    /// scriptrs native Parakeet v2 directory; omit to download.
    #[arg(long)]
    parakeet_dir: Option<PathBuf>,
    /// CTranslate2 Whisper model directory (turbo); enables the CTranslate2 leg.
    #[cfg(feature = "ct2")]
    #[arg(long)]
    ct2_model_dir: Option<PathBuf>,
    /// Load CTranslate2 before the cudakit engines (default: after).
    #[cfg(feature = "ct2")]
    #[arg(long)]
    ct2_first: bool,
    /// Mixed-load soak seconds for the CTranslate2 leg (1200 = the 20 minutes of the plan; 0 skips).
    #[cfg(feature = "ct2")]
    #[arg(long, default_value_t = 1200)]
    mixed_load_s: u64,
}

#[derive(Debug, Serialize)]
struct Stage {
    stage: &'static str,
    vram_used_bytes: u64,
    libraries: Vec<MappedLib>,
    cublas_pair_in_one_dir: Option<bool>,
}

#[derive(Debug, Serialize)]
struct Together {
    speakrs_s: f64,
    scriptrs_s: f64,
    wall_s: f64,
}

#[derive(Debug, Serialize)]
struct Nsys {
    profile_command: String,
    context_count_query: &'static str,
}

#[derive(Debug, Serialize)]
struct S5Data {
    findings: &'static [Finding],
    context: ContextProbe,
    ct2_first: Option<bool>,
    stages: Vec<Stage>,
    alone_speakrs_s: Vec<f64>,
    alone_scriptrs_s: Vec<f64>,
    together: Vec<Together>,
    contention: Option<Contention>,
    ct2_alone_s: Option<Vec<f64>>,
    ct2_env: Vec<(String, String)>,
    mixed_load: Option<MixedLoad>,
    nsys: Nsys,
}

fn main() -> ExitCode {
    match run(&Args::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("spike-coresidency: {error}");
            ExitCode::FAILURE
        }
    }
}

fn stage(name: &'static str, target: GpuTarget) -> Result<Stage> {
    let used = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?.finish()?;
    let libraries = maps::snapshot().unwrap_or_default();
    Ok(Stage {
        stage: name,
        vram_used_bytes: used.peak_bytes,
        cublas_pair_in_one_dir: maps::cublas_pair_in_one_dir(&libraries),
        libraries,
    })
}

fn run(args: &Args) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let mut audio = wav::read_mono_16k(&args.audio)?;
    audio.truncate((args.max_audio_s * f64::from(wav::SAMPLE_RATE)) as usize);
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
    let context = probe_context()?;
    let dirs = ModelDirs {
        speakrs: args.speakrs_models_dir.clone(),
        parakeet: args.parakeet_dir.clone(),
    };
    let mut stages = vec![stage("start", target)?];

    #[cfg(feature = "ct2")]
    let mut ct2 = None;
    #[cfg(feature = "ct2")]
    if args.ct2_first {
        ct2 = load_ct2(args, target, &mut stages)?;
    }
    let mut speakrs = engines::load_speakrs(&dirs)?;
    stages.push(stage("speakrs loaded", target)?);
    let mut parakeet = engines::load_parakeet(&dirs)?;
    stages.push(stage("scriptrs loaded", target)?);
    #[cfg(feature = "ct2")]
    if !args.ct2_first {
        ct2 = load_ct2(args, target, &mut stages)?;
    }

    let repeats = args.repeats.max(1);
    let mut alone_speakrs_s = Vec::new();
    let mut alone_scriptrs_s = Vec::new();
    for _ in 0..repeats {
        alone_speakrs_s.push(engines::run_speakrs(&mut speakrs, &audio)?);
        alone_scriptrs_s.push(engines::run_parakeet(&parakeet, &audio)?);
    }
    let together = (0..repeats)
        .map(|_| run_together(&mut speakrs, &mut parakeet, &audio))
        .collect::<Result<Vec<_>>>()?;
    stages.push(stage("after runs", target)?);

    let contention = contention_of(&alone_speakrs_s, &alone_scriptrs_s, &together);
    #[cfg(feature = "ct2")]
    let (ct2_alone_s, mixed_load) = ct2_leg(
        args,
        target,
        ct2.as_ref(),
        &mut speakrs,
        &mut parakeet,
        &audio,
    )?;
    #[cfg(not(feature = "ct2"))]
    let (ct2_alone_s, mixed_load) = (None, None);

    let vram = sampler.finish()?;
    let data = S5Data {
        findings: FINDINGS,
        context,
        ct2_first: ct2_first(args),
        stages,
        alone_speakrs_s,
        alone_scriptrs_s,
        together,
        contention,
        ct2_alone_s,
        ct2_env: ct2_env(),
        mixed_load,
        nsys: nsys_hint(args),
    };
    RunRecord::new("S5", "spike-coresidency", data)
        .with_gpu(target, vram)
        .write_json(&args.out_dir.join("S5.json"))
}

fn run_together(
    speakrs: &mut Diarizer,
    parakeet: &mut scriptrs::LongFormTranscriptionPipeline,
    audio: &[f32],
) -> Result<Together> {
    let started = std::time::Instant::now();
    let (speakrs_s, scriptrs_s) = std::thread::scope(|scope| {
        let diar = scope.spawn(move || engines::run_speakrs(speakrs, audio));
        let asr = scope.spawn(move || engines::run_parakeet(parakeet, audio));
        (diar.join(), asr.join())
    });
    let panicked = || spike_common::SpikeError::Invalid("engine thread panicked".into());
    Ok(Together {
        speakrs_s: speakrs_s.map_err(|_| panicked())??,
        scriptrs_s: scriptrs_s.map_err(|_| panicked())??,
        wall_s: started.elapsed().as_secs_f64(),
    })
}

fn contention_of(
    alone_speakrs: &[f64],
    alone_scriptrs: &[f64],
    together: &[Together],
) -> Option<Contention> {
    let column = |f: fn(&Together) -> f64| median(&together.iter().map(f).collect::<Vec<_>>());
    contention(
        median(alone_speakrs)?,
        median(alone_scriptrs)?,
        column(|t| t.speakrs_s)?,
        column(|t| t.scriptrs_s)?,
        column(|t| t.wall_s)?,
    )
}

fn nsys_hint(args: &Args) -> Nsys {
    let out = args.out_dir.join("S5");
    let invocation: Vec<String> = std::env::args().collect();
    Nsys {
        profile_command: format!(
            "nsys profile -o {} --trace=cuda --force-overwrite=true {}",
            out.display(),
            invocation.join(" ")
        ),
        context_count_query: "nsys export --type sqlite S5.nsys-rep && sqlite3 S5.sqlite \
            'SELECT COUNT(DISTINCT contextId) FROM CUPTI_ACTIVITY_KIND_KERNEL'",
    }
}

#[cfg(feature = "ct2")]
fn ct2_first(args: &Args) -> Option<bool> {
    args.ct2_model_dir.as_ref().map(|_| args.ct2_first)
}

#[cfg(not(feature = "ct2"))]
fn ct2_first(_args: &Args) -> Option<bool> {
    None
}

/// CTranslate2's documented allocator settings, as set for this run.
fn ct2_env() -> Vec<(String, String)> {
    ["CT2_CUDA_ALLOCATOR", "CT2_CUDA_CACHING_ALLOCATOR_CONFIG"]
        .iter()
        .filter_map(|name| {
            std::env::var(name)
                .ok()
                .map(|value| ((*name).to_owned(), value))
        })
        .collect()
}

#[cfg(feature = "ct2")]
fn load_ct2(
    args: &Args,
    target: GpuTarget,
    stages: &mut Vec<Stage>,
) -> Result<Option<engines::ct2::Whisper>> {
    let Some(dir) = &args.ct2_model_dir else {
        return Ok(None);
    };
    let model = engines::ct2::load(dir)?;
    stages.push(stage("ct2 loaded", target)?);
    Ok(Some(model))
}

#[cfg(feature = "ct2")]
fn ct2_leg(
    args: &Args,
    target: GpuTarget,
    ct2: Option<&engines::ct2::Whisper>,
    speakrs: &mut Diarizer,
    parakeet: &mut scriptrs::LongFormTranscriptionPipeline,
    audio: &[f32],
) -> Result<(Option<Vec<f64>>, Option<MixedLoad>)> {
    let Some(model) = ct2 else {
        return Ok((None, None));
    };
    let alone = (0..args.repeats.max(1))
        .map(|_| engines::ct2::run(model, audio))
        .collect::<Result<Vec<_>>>()?;
    let mixed = (args.mixed_load_s > 0)
        .then(|| {
            spike_coresidency::mixed::run(
                target,
                args.mixed_load_s,
                spike_coresidency::mixed::Engines {
                    speakrs,
                    parakeet,
                    ct2: Some(model),
                },
                audio,
            )
        })
        .transpose()?;
    Ok((Some(alone), mixed))
}
