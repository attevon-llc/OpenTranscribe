//! Speaker gender over reference speaker turns, on the CPU backend and the CUDA path side by
//! side: the parity leg of the gender model on real recordings (baseline-3).
//!
//! For each `--file NAME=AUDIO.wav=LABELS.jsonl` (16 kHz mono s16 audio; the speaker bank's
//! `ot-speaker-bank-labels/v1` rows, `ref_speaker`, `start_s`, `end_s`), every reference speaker's
//! turns go through the engine's window policy (`select_windows`, the Python task's), each window
//! is classified by every requested backend, and the votes are taken as `SpeakerGender` does.
//! Prints one JSON document: per speaker the windows, per-window `[female, male]` of each
//! backend, the verdicts, the largest device-vs-cpu |Δp|, and per backend the load and
//! classification time.
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 cargo run --release --locked \
//!   -p ot-engine-diar --features kernels --example gender_b3 -- \
//!   --model <models root>/gender/<revision> --backend cpu --backend cuda \
//!   --file ES2004a=/path/ES2004a.Mix-Headset.wav=benchmark/speaker_bank/labels/ami/ES2004a.labels.jsonl
//! ```

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Instant;

use clap::Parser;
use ot_encoder::cpu::Compute;
use ot_engine_diar::gender::{
    GenderClassifier, GenderPolicy, Probabilities, SAMPLE_RATE, select_windows, vote,
};
use ot_engine_diar::gender_model::{GenderDevice, GenderProvenance, Wav2vec2Gender};
use serde_json::{Value, json};

type Result<T = (), E = Box<dyn std::error::Error>> = std::result::Result<T, E>;

#[derive(Parser)]
struct Args {
    /// The `gender` model set directory (model.safetensors, config.json,
    /// preprocessor_config.json).
    #[arg(long)]
    model: PathBuf,
    /// `cpu` and/or `cuda` (visible device 0); the first is the reference for |Δp|.
    #[arg(long = "backend", required = true)]
    backends: Vec<String>,
    /// `NAME=AUDIO.wav=LABELS.jsonl`, repeated.
    #[arg(long = "file", required = true)]
    files: Vec<String>,
    /// The policy's clip cap, seconds.
    #[arg(long, default_value_t = 20.0)]
    max_clip_seconds: f64,
    /// Repository, revision and licence recorded in the export.
    #[arg(long, default_value = "prithivMLmods/Common-Voice-Gender-Detection")]
    repository: String,
    #[arg(long, default_value = "ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee")]
    revision: String,
}

fn read_wav(path: &PathBuf) -> Result<Vec<f32>> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if spec.sample_rate != 16_000 || spec.channels != 1 || spec.bits_per_sample != 16 {
        return Err(format!("{}: expected 16 kHz mono s16, got {spec:?}", path.display()).into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<Vec<f32>, _>>()?)
}

fn read_turns(path: &PathBuf) -> Result<BTreeMap<String, Vec<(f64, f64)>>> {
    let mut by_speaker: BTreeMap<String, Vec<(f64, f64)>> = BTreeMap::new();
    for line in std::fs::read_to_string(path)?.lines() {
        let row: Value = serde_json::from_str(line)?;
        let speaker = row["ref_speaker"].as_str().ok_or("ref_speaker")?.to_owned();
        let start = row["start_s"].as_f64().ok_or("start_s")?;
        let end = row["end_s"].as_f64().ok_or("end_s")?;
        by_speaker.entry(speaker).or_default().push((start, end));
    }
    Ok(by_speaker)
}

fn device(name: &str) -> Result<GenderDevice> {
    match name {
        "cpu" => Ok(GenderDevice::Cpu {
            compute: Arc::new(Compute::new(8)?),
        }),
        "cuda" => Ok(GenderDevice::Cuda { ordinal: 0 }),
        other => Err(format!("unknown backend `{other}`").into()),
    }
}

/// The same rounding `SpeakerGender` applies to a window's bounds.
fn sample(seconds: f64, len: usize) -> usize {
    ((seconds * SAMPLE_RATE).round() as usize).min(len)
}

fn main() -> Result {
    let args = Args::parse();
    let policy = GenderPolicy::new(args.max_clip_seconds)?;
    let provenance = GenderProvenance {
        repository: args.repository.clone(),
        revision: args.revision.clone(),
        license: "Apache-2.0".into(),
    };
    let mut models = Vec::new();
    for name in &args.backends {
        let started = Instant::now();
        let model = Wav2vec2Gender::load(&args.model, &provenance, device(name)?)?;
        models.push((name.clone(), model, started.elapsed().as_secs_f64()));
    }
    let mut seconds = vec![0.0_f64; models.len()];
    let mut clips_run = 0usize;
    let mut max_dp = 0.0_f32;
    let mut files = Vec::new();
    for spec in &args.files {
        let mut parts = spec.splitn(3, '=');
        let (Some(name), Some(audio), Some(labels)) = (parts.next(), parts.next(), parts.next())
        else {
            return Err(format!("--file {spec}: want NAME=AUDIO=LABELS").into());
        };
        let pcm = read_wav(&PathBuf::from(audio))?;
        let mut speakers = Vec::new();
        for (speaker, turns) in read_turns(&PathBuf::from(labels))? {
            let windows = select_windows(&turns, policy);
            let mut per_backend: Vec<Vec<Probabilities>> = vec![Vec::new(); models.len()];
            let mut used = Vec::new();
            for &(s, e) in &windows {
                let (a, b) = (sample(s, pcm.len()), sample(e, pcm.len()));
                if b.saturating_sub(a) < ot_engine_diar::gender::MIN_SAMPLES {
                    continue;
                }
                used.push((s, e));
                clips_run += 1;
                for (i, (_, model, _)) in models.iter().enumerate() {
                    let started = Instant::now();
                    per_backend[i].push(model.classify(&pcm[a..b])?);
                    seconds[i] += started.elapsed().as_secs_f64();
                }
            }
            let mut speaker_dp = 0.0_f32;
            for other in per_backend.iter().skip(1) {
                for (p, q) in per_backend[0].iter().zip(other) {
                    speaker_dp = speaker_dp.max((p[0] - q[0]).abs()).max((p[1] - q[1]).abs());
                }
            }
            max_dp = max_dp.max(speaker_dp);
            let backends: Vec<Value> = models
                .iter()
                .zip(&per_backend)
                .map(|((name, _, _), probs)| {
                    let verdict = vote(probs);
                    json!({
                        "backend": name,
                        "label": verdict.as_ref().map(|g| g.label.clone()),
                        "confidence": verdict.as_ref().map(|g| g.confidence),
                        "windows_p_female_male": probs,
                    })
                })
                .collect();
            speakers.push(json!({
                "speaker": speaker,
                "windows_s": used,
                "max_abs_dp_vs_first_backend": speaker_dp,
                "backends": backends,
            }));
        }
        files.push(json!({ "file": name, "speakers": speakers }));
    }
    let timing: Vec<Value> = models
        .iter()
        .zip(&seconds)
        .map(|((name, _, load_s), s)| {
            json!({
                "backend": name,
                "load_s": load_s,
                "classify_s": s,
                "clips": clips_run,
                "ms_per_clip": if clips_run > 0 { 1e3 * s / clips_run as f64 } else { 0.0 },
            })
        })
        .collect();
    let doc = json!({
        "model": args.model,
        "max_clip_seconds": args.max_clip_seconds,
        "max_abs_dp_vs_first_backend": max_dp,
        "timing": timing,
        "files": files,
    });
    println!("{}", serde_json::to_string_pretty(&doc)?);
    Ok(())
}
