//! S4: drift of speakrs embeddings from the v4 sidecar's, per math mode.
//!
//! `data` of the run record is [`S4Data`]: the embedding dimension, the checkpoint identity,
//! per math mode a cosine summary against the reference (when given) and the per-window
//! cosines, and FP32 against TF32.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Serialize;
use spike_common::gpu::GpuTarget;
use spike_common::result::{RunRecord, write_atomic};
use spike_common::stats::Summary;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler};
use spike_common::{Result, SpikeError};
use spike_diar::cli::MathArg;
use spike_diar::drift::{VECTORS_SCHEMA, VectorFile, cosines};
use spike_diar::embed::{self, FileIdentity};
use spike_diar::windows::WindowList;

use crate::Args;
use crate::windows_io::{WindowAudio, load};

#[derive(Debug, Serialize)]
struct MathResult {
    math: &'static str,
    /// Cosine against the v4 sidecar vectors; `min` is the p0 the plan asks for.
    vs_reference: Option<Summary>,
    /// Window id to cosine, for plotting and for finding the worst windows.
    cosine_by_window: BTreeMap<String, f64>,
}

#[derive(Debug, Serialize)]
struct S4Data {
    windows: usize,
    dimension: usize,
    checkpoint: Vec<FileIdentity>,
    reference_checkpoint: Option<serde_json::Value>,
    math: Vec<MathResult>,
    fp32_vs_tf32: Option<Summary>,
}

pub(crate) fn run(args: &Args, out_dir: &Path) -> Result<()> {
    let target = GpuTarget::from_process_env()?;
    let list = load(&args.windows)?;
    let reference = args.reference.as_deref().map(read_vectors).transpose()?;
    let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
    let bundle = embed::model_bundle(args.models_dir.as_deref(), args.speakrs_mode)?;

    let mut per_math = Vec::new();
    let mut by_math = Vec::new();
    for math in [MathArg::Fp32, MathArg::Tf32] {
        let mut model = embed::embedding_model(&bundle, args.speakrs_mode, math)?;
        let vectors = embed_windows(&mut model, &list, args)?;
        let file = VectorFile {
            schema: VECTORS_SCHEMA.to_owned(),
            source: format!("speakrs-{}-{}", args.speakrs_mode.label(), math.label()),
            checkpoint: serde_json::Value::Null,
            vectors: vectors.clone(),
        };
        write_json(
            &out_dir.join(format!("S4-vectors-{}.json", math.label())),
            &file,
        )?;
        per_math.push(math_result(math, &vectors, reference.as_ref())?);
        by_math.push(vectors);
    }
    let dimension = by_math[0].values().next().map_or(0, Vec::len);
    let fp32_vs_tf32 = Summary::of(&cosines(&by_math[0], &by_math[1])?);
    let vram = sampler.finish()?;

    let data = S4Data {
        windows: list.windows.len(),
        dimension,
        checkpoint: embed::checkpoint_identity(&bundle)?,
        reference_checkpoint: reference.as_ref().map(|r| r.checkpoint.clone()),
        math: per_math,
        fp32_vs_tf32,
    };
    RunRecord::new("S4", "spike-embed-drift", data)
        .with_gpu(target, vram)
        .write_json(&out_dir.join("S4.json"))
}

fn embed_windows(
    model: &mut speakrs::inference::EmbeddingModel,
    list: &WindowList,
    args: &Args,
) -> Result<BTreeMap<String, Vec<f32>>> {
    let mut audio = WindowAudio::default();
    let mut vectors = BTreeMap::new();
    for window in &list.windows {
        let samples = audio.samples(&args.audio_dir, window)?;
        vectors.insert(window.id.clone(), embed::embed_tiled(model, samples)?);
    }
    Ok(vectors)
}

fn math_result(
    math: MathArg,
    vectors: &BTreeMap<String, Vec<f32>>,
    reference: Option<&VectorFile>,
) -> Result<MathResult> {
    let Some(reference) = reference else {
        return Ok(MathResult {
            math: math.label(),
            vs_reference: None,
            cosine_by_window: BTreeMap::new(),
        });
    };
    let values = cosines(vectors, &reference.vectors)?;
    Ok(MathResult {
        math: math.label(),
        vs_reference: Summary::of(&values),
        cosine_by_window: vectors.keys().cloned().zip(values).collect(),
    })
}

fn read_vectors(path: &Path) -> Result<VectorFile> {
    let bytes = std::fs::read(path).map_err(|source| SpikeError::Io {
        op: "read",
        path: path.to_path_buf(),
        source,
    })?;
    serde_json::from_slice(&bytes).map_err(|source| SpikeError::Json {
        context: path.display().to_string(),
        source,
    })
}

fn write_json(path: &Path, value: &impl Serialize) -> Result<()> {
    let text = serde_json::to_string(value).map_err(|source| SpikeError::Json {
        context: path.display().to_string(),
        source,
    })?;
    write_atomic(path, text.as_bytes())
}
