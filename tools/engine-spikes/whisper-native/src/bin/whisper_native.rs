//! The native Whisper spike's device runs (feature `cuda`; GPU 1 only, in the M0-N leg)
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 whisper-native transcribe --model DIR --kernels DIR --windows DIR \
//!     [--batch 8] [--group 4] [--language en|auto] [--out FILE]
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 whisper-native parity --model DIR --kernels DIR --reference DIR \
//!     [--batch 8] [--out FILE]
//! ```
//!
//! `transcribe` decodes the windows `py/fw_windows.py dump` wrote and prints (or writes) one
//! JSON result: windows with text, tokens and file-time words, stage times, wall time, RTF⁻¹
//! and device memory. `parity` compares, stage by stage, against `py/hf_reference.py`'s
//! `transformers` oracle: device log-mel against faster-whisper's features, encoder output,
//! and greedy tokens at batch 1 and at `--batch` (the survey §8 token-parity and determinism
//! gates).

use std::path::{Path, PathBuf};

use anyhow::Context;
use clap::{Parser, Subcommand};
use ot_whisper::gpu::pipeline::{Engine, Options};
use ot_whisper::windows::WindowFile;
use safetensors::SafeTensors;
use serde_json::json;

#[derive(Parser)]
#[command(about = "Native Whisper spike (S11) on the GPU named by CUDA_VISIBLE_DEVICES")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(clap::Args)]
struct Load {
    /// Exported model directory (xtask export-whisper)
    #[arg(long)]
    model: PathBuf,
    /// Kernel build directory (kernels/build-ptx.sh)
    #[arg(long)]
    kernels: PathBuf,
    /// Windows decoded together
    #[arg(long, default_value_t = 8)]
    batch: usize,
    /// Windows per encoder pass
    #[arg(long, default_value_t = 4)]
    group: usize,
    /// Time cuBLASLt candidates per GEMM shape
    #[arg(long)]
    tune: bool,
    /// cuBLASLt for every GEMM, no GEMV kernels
    #[arg(long)]
    cublas_only: bool,
}

#[derive(Subcommand)]
enum Cmd {
    /// Transcribe a dumped window list
    Transcribe {
        #[command(flatten)]
        load: Load,
        /// Directory with windows.json and audio.f32
        #[arg(long)]
        windows: PathBuf,
        /// Language code, or auto to detect per window
        #[arg(long, default_value = "en")]
        language: String,
        /// Only the first N windows
        #[arg(long)]
        limit: Option<usize>,
        /// Write the JSON result here instead of standard output
        #[arg(long)]
        out: Option<PathBuf>,
    },
    /// Stage-by-stage parity against py/hf_reference.py's output
    Parity {
        #[command(flatten)]
        load: Load,
        /// Directory with reference.safetensors and reference.json
        #[arg(long)]
        reference: PathBuf,
        /// Write the JSON result here instead of standard output
        #[arg(long)]
        out: Option<PathBuf>,
    },
}

fn engine(l: &Load, language: Option<String>) -> anyhow::Result<Engine> {
    let opts = Options {
        batch: l.batch,
        group: l.group.min(l.batch),
        language,
        tune: l.tune,
        cublas_only: l.cublas_only,
    };
    Ok(Engine::load(&l.model, &l.kernels, opts)?)
}

fn emit(out: Option<&Path>, v: &serde_json::Value) -> anyhow::Result<()> {
    let text = serde_json::to_string_pretty(v)? + "\n";
    match out {
        Some(p) => std::fs::write(p, text).with_context(|| p.display().to_string())?,
        None => print!("{text}"),
    }
    Ok(())
}

/// Relative L2 and max-abs error of `a` against `r`
fn diff(a: &[f32], r: &[f32]) -> serde_json::Value {
    let (mut d2, mut r2, mut mx) = (0f64, 0f64, 0f64);
    for (x, y) in a.iter().zip(r) {
        let d = f64::from(*x - *y);
        d2 += d * d;
        r2 += f64::from(*y) * f64::from(*y);
        mx = mx.max(d.abs());
    }
    json!({"rel_l2": (d2 / r2.max(1e-30)).sqrt(), "max_abs": mx, "len_equal": a.len() == r.len()})
}

#[derive(serde::Deserialize)]
struct Reference {
    language: String,
    windows: Vec<usize>,
    tokens: Vec<Vec<u32>>,
    encoder_windows: usize,
}

fn f32s(st: &SafeTensors<'_>, name: &str) -> anyhow::Result<Vec<f32>> {
    let t = st.tensor(name)?;
    anyhow::ensure!(t.dtype() == safetensors::Dtype::F32, "{name} is not F32");
    Ok(t.data()
        .as_chunks::<4>()
        .0
        .iter()
        .map(|&c| f32::from_le_bytes(c))
        .collect())
}

fn parity(l: &Load, dir: &Path, out: Option<&Path>) -> anyhow::Result<()> {
    let r: Reference = serde_json::from_slice(&std::fs::read(dir.join("reference.json"))?)?;
    let bytes = std::fs::read(dir.join("reference.safetensors"))?;
    let st = SafeTensors::deserialize(&bytes)?;
    let features = f32s(&st, "features")?;
    let n = r.windows.len();
    let mut e = engine(l, Some(r.language.clone()))?;
    let per = e.manifest.dims.n_mels * ot_whisper::config::MEL_FRAMES;
    // front end: the dumped windows' audio through the device log-mel
    let (wf, audio) = WindowFile::load(&dir.join("windows"))?;
    let win_audio = r
        .windows
        .iter()
        .map(|&i| wf.windows[i].audio(&audio))
        .collect::<ot_whisper::Result<Vec<_>>>()?;
    let ours = e.features(&win_audio)?;
    let front: Vec<_> = (0..n)
        .map(|k| {
            diff(
                &ours[k * per..(k + 1) * per],
                &features[k * per..(k + 1) * per],
            )
        })
        .collect();
    let mut enc = vec![];
    for k in 0..r.encoder_windows.min(n) {
        let reference = f32s(&st, &format!("encoder.{k}"))?;
        enc.push(diff(
            &e.encoder_output(&features[k * per..(k + 1) * per])?,
            &reference,
        ));
    }
    let batched = e.decode_features(&features, n, &r.language, l.batch)?;
    let one = e.decode_features(&features, n, &r.language, 1)?;
    let same_ref = batched
        .iter()
        .zip(&r.tokens)
        .filter(|(a, b)| a == b)
        .count();
    let same_b1 = batched.iter().zip(&one).filter(|(a, b)| a == b).count();
    let differing: Vec<_> = (0..n)
        .filter(|&k| batched[k] != r.tokens[k])
        .map(|k| json!({"window": r.windows[k], "ours": batched[k], "reference": r.tokens[k]}))
        .collect();
    emit(
        out,
        &json!({
            "windows": n,
            "front_end": front,
            "encoder": enc,
            "tokens_identical_to_reference": same_ref,
            "tokens_identical_batch1_vs_batch": same_b1,
            "batch": l.batch,
            "differing": differing,
        }),
    )
}

fn main() -> anyhow::Result<()> {
    match Cli::parse().cmd {
        Cmd::Transcribe {
            load,
            windows,
            language,
            limit,
            out,
        } => {
            let lang = (language != "auto").then_some(language);
            let mut e = engine(&load, lang)?;
            let (wf, audio) = WindowFile::load(&windows)?;
            let t = e.transcribe(&wf, &audio, limit)?;
            emit(
                out.as_deref(),
                &json!({
                    "model": e.manifest.source,
                    "batch": load.batch,
                    "group": load.group,
                    "scratch_bytes": e.scratch_bytes,
                    "weights_bytes": e.manifest.weights.bytes,
                    "rtf_inverse": t.audio_s / t.wall_s,
                    "transcript": t,
                }),
            )?;
        }
        Cmd::Parity {
            load,
            reference,
            out,
        } => parity(&load, &reference, out.as_deref())?,
    }
    Ok(())
}
