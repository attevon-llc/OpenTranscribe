//! Speaker bank producer `rust-speakrs`: runs the engine's speakrs pipeline on each recording of
//! a TSV and writes its `chunk` key set (plan A.4, the speaker clustering design notes).
//!
//! ```text
//! scripts/bench/speaker_bank/bank.py recordings --set small > small.tsv
//! cargo run --release -p ot-engine-diar --features cuda-rtx30 --example diar_bank -- export \
//!     --models-dir <speakrs model dir> --recordings small.tsv \
//!     --bank-root <main checkout>/benchmark/speaker_bank --mode cuda --code-commit <sha>
//! ```
//!
//! `embed` writes a `rust-embed` `speaker` key from an items plan through the engine's
//! `EmbedStage` (`diar_bank_embed/mod.rs`); the lite-parity study runs it in CPU and CUDA mode
//! (`scripts/bench/lite_parity/run-lite-parity.sh`).
//!
//! Run it through `scripts/bench/speaker_bank/run-bank.sh` (host lock, GPU guard, verify before and
//! after). A recording whose files already exist is skipped; a partial set stops the run; nothing
//! is ever overwritten. The `cluster` subcommand (stored artifacts through Rust clustering) is
//! added with the cross-file clustering.
//!
//! Stored per recording (`sets/<key_id>/<dataset>/<recording_id>.*`): `safetensors` with
//! `segmentation_u8 [chunks, frames, 3]`, `embeddings [chunks, 3, 256]` (as the model emits),
//! `chunk_start_s`, `hard_clusters [chunks, 3]` and `centroids [k, 256]`; `rows.jsonl` (one row per
//! centroid); `rttm` (exclusive), `full.rttm` (overlapping) and `hyp.json` (`ot-parity-hyp/v1`,
//! turns only). speakrs keeps its AHC labels and VBx responsibilities private, so those stages
//! are not stored (`stages_available` says so).

use std::fmt::Write as _;
use std::path::{Path, PathBuf};

use clap::{Parser, Subcommand, ValueEnum};
use ot_engine_diar::DiarBackend;
use ot_engine_diar::bank::{
    BankError, BankFile, ROWS_SCHEMA, Tensor, TensorData, chunk_policy_v1, key_document,
    rows_jsonl, sha256_hex, validate_rows, write_new,
};
use ot_engine_diar::load::{LoadSpec, Math, Mode, StreamPriority, load, required_files};
use ot_engine_diar::speakrs_backend::SpeakrsBackend;
use ot_engine_gpu::{ModelId, Residency};
use serde_json::{Value, json};

#[path = "diar_bank_embed/mod.rs"]
mod embed;

type BoxError = Box<dyn std::error::Error>;

const SAMPLE_RATE: usize = 16_000;
const STAGES: [&str; 5] = [
    "segmentation_u8",
    "embeddings",
    "chunk_start_s",
    "hard_clusters",
    "centroids",
];

/// The speaker bank's engine producer.
#[derive(Debug, Parser)]
struct Args {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Write the `chunk` key set of every recording in a TSV (dataset, id, split, audio, sha256).
    Export {
        /// The provisioned speakrs model directory.
        #[arg(long)]
        models_dir: PathBuf,
        /// `bank.py recordings --set NAME` output.
        #[arg(long)]
        recordings: PathBuf,
        /// The bank root (`benchmark/speaker_bank` of the main checkout).
        #[arg(long)]
        bank_root: PathBuf,
        /// Execution mode.
        #[arg(long, value_enum, default_value_t = ModeArg::Cuda)]
        mode: ModeArg,
        /// Matrix-multiply precision of both nets.
        #[arg(long, value_enum, default_value_t = MathArg::Fp32)]
        math: MathArg,
        /// The code commit recorded as provenance.
        #[arg(long)]
        code_commit: String,
    },
    /// Write the `rust-embed` `speaker` key of an items plan (`ot-vendor-items/v1`, one file per
    /// recording) through the engine's `EmbedStage`.
    Embed {
        /// The provisioned speakrs model directory.
        #[arg(long)]
        models_dir: PathBuf,
        /// `bank.py recordings --set NAME` output.
        #[arg(long)]
        recordings: PathBuf,
        /// The bank root (`benchmark/speaker_bank` of the main checkout).
        #[arg(long)]
        bank_root: PathBuf,
        /// The directory of `<recording_id>.items.json` plans.
        #[arg(long)]
        items_dir: PathBuf,
        /// The key's segmentation: `system:<chunk key_id>` or `vendor-sim:<recipe slug>`.
        #[arg(long)]
        segmentation: String,
        /// Execution mode (`cpu` is the lite engine's).
        #[arg(long, value_enum)]
        mode: ModeArg,
        /// Embedding precision (`fp32` on the CPU; the card's profile value on CUDA).
        #[arg(long, value_enum)]
        math: MathArg,
        /// The code commit recorded as provenance.
        #[arg(long)]
        code_commit: String,
    },
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum ModeArg {
    Cpu,
    Cuda,
    CudaFast,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum MathArg {
    Fp32,
    Tf32,
}

struct Recording {
    dataset: String,
    id: String,
    split: String,
    audio: PathBuf,
    sha256: String,
}

fn read_recordings(path: &Path) -> Result<Vec<Recording>, BoxError> {
    std::fs::read_to_string(path)?
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|line| {
            let f: Vec<&str> = line.split('\t').collect();
            let [dataset, id, split, audio, sha256] = f[..] else {
                return Err(format!("expected 5 tab-separated fields: {line}").into());
            };
            Ok(Recording {
                dataset: dataset.into(),
                id: id.into(),
                split: split.into(),
                audio: audio.into(),
                sha256: sha256.into(),
            })
        })
        .collect()
}

fn read_wav(path: &Path) -> Result<Vec<f32>, BoxError> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if (spec.sample_rate, spec.channels, spec.bits_per_sample) != (16_000, 1, 16) {
        return Err(format!("{}: expected 16 kHz mono 16-bit PCM", path.display()).into());
    }
    reader
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32768.0).map_err(Into::into))
        .collect()
}

/// sha256 of each model file in the directory the mode needs, split into the embedding net and
/// the rest (segmentation and PLDA), keyed by file name.
fn model_digests(dir: &Path, mode: Mode) -> Result<(Value, Value), BoxError> {
    let (mut embedding, mut segmentation) = (serde_json::Map::new(), serde_json::Map::new());
    for name in required_files(mode) {
        let digest = sha256_hex(&std::fs::read(dir.join(&name))?);
        let target = if name.contains("wespeaker") {
            &mut embedding
        } else {
            &mut segmentation
        };
        target.insert(name, Value::String(digest));
    }
    Ok((Value::Object(embedding), Value::Object(segmentation)))
}

fn identity(dir: &Path, mode: Mode, math: Math, step_s: f64) -> Result<Value, BoxError> {
    let (embedding, segmentation) = model_digests(dir, mode)?;
    let model = |name: &str, weights: Value| {
        json!({
            "name": name,
            "repository": speakrs::models::MODEL_REPOSITORY,
            "revision": speakrs::models::MODEL_REVISION,
            "weights_sha256": weights,
        })
    };
    let mut seg = model("speakrs-segmentation-and-plda", segmentation);
    seg["kind"] = json!("model");
    // The embeddings follow the engine's voiceprint recipe too (`load` refuses a speakrs without
    // it), so the key names it as the engine's provenance does: `space.py` matches the two forms.
    let mut emb = model("wespeaker-voxceleb-resnet34-onnx", embedding);
    emb["revision"] = json!(format!(
        "{}+{}",
        speakrs::models::MODEL_REVISION,
        ot_engine_diar::recipe::VOICEPRINT_RECIPE
    ));
    let mut policy = chunk_policy_v1();
    policy["normalisation"] = json!("none");
    policy["math"] = json!(math.as_str());
    policy["execution"] = json!(mode.as_str());
    policy["step_s"] = json!(step_s);
    Ok(json!({
        "producer": "rust-speakrs",
        "kind": "chunk",
        "embedding_model": emb,
        "segmentation": seg,
        "policy": policy,
    }))
}

fn rttm(id: &str, turns: &[(f64, f64, String)]) -> String {
    let mut sorted: Vec<_> = turns.to_vec();
    sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    sorted.iter().fold(String::new(), |mut out, (s, e, spk)| {
        let _ = writeln!(
            out,
            "SPEAKER {id} 1 {s:.3} {:.3} <NA> <NA> {spk} <NA> <NA>",
            e - s
        );
        out
    })
}

fn turns(segments: &[speakrs::segment::Segment]) -> Vec<(f64, f64, String)> {
    segments
        .iter()
        .map(|s| (s.start, s.end, s.speaker.clone()))
        .collect()
}

fn hyp(
    rec: &Recording,
    duration_s: f64,
    exclusive: &[(f64, f64, String)],
) -> Result<Vec<u8>, BoxError> {
    let doc = json!({
        "schema": "ot-parity-hyp/v1",
        "recording_id": rec.id,
        "system": "rust-speakrs",
        "audio_sha256": rec.sha256,
        "duration_s": duration_s,
        "words": [],
        "turns": exclusive.iter().map(|(s, e, spk)| json!({"start": s, "end": e, "speaker": spk})).collect::<Vec<_>>(),
        "system_meta": {"engine": "ot-engine-diar"},
    });
    Ok((serde_json::to_string_pretty(&doc)? + "\n").into_bytes())
}

fn tensor<T>(
    shape: Vec<usize>,
    values: Vec<T>,
    wrap: fn(Vec<T>) -> TensorData,
) -> Result<Tensor, BankError> {
    Tensor::new(shape, wrap(values))
}

fn chunk_file(
    result: &speakrs::pipeline::DiarizationResult,
    step_s: f64,
    metadata: std::collections::BTreeMap<String, String>,
) -> Result<(BankFile, Vec<String>), BoxError> {
    let seg = &result.segmentations;
    let segmentation: Vec<u8> = seg.iter().map(|v| u8::from(*v > 0.5)).collect();
    let embeddings: Vec<f32> = result.embeddings.iter().copied().collect();
    let chunks = seg.shape()[0];
    let starts: Vec<f64> = (0..chunks).map(|i| i as f64 * step_s).collect();
    let clusters: Vec<i32> = result.hard_clusters.iter().copied().collect();
    let centroids = result.speaker_centroids();
    let labels: Vec<String> = centroids.iter().map(|c| c.label.clone()).collect();
    let flat: Vec<f32> = centroids
        .iter()
        .flat_map(|c| c.embedding.iter().copied())
        .collect();
    let mut tensors = std::collections::BTreeMap::new();
    tensors.insert(
        "segmentation_u8".to_owned(),
        tensor(seg.shape().to_vec(), segmentation, TensorData::U8)?,
    );
    tensors.insert(
        "embeddings".to_owned(),
        tensor(
            result.embeddings.shape().to_vec(),
            embeddings,
            TensorData::F32,
        )?,
    );
    tensors.insert(
        "chunk_start_s".to_owned(),
        tensor(vec![chunks], starts, TensorData::F64)?,
    );
    tensors.insert(
        "hard_clusters".to_owned(),
        tensor(
            result.hard_clusters.shape().to_vec(),
            clusters,
            TensorData::I32,
        )?,
    );
    tensors.insert(
        "centroids".to_owned(),
        tensor(vec![centroids.len(), 256], flat, TensorData::F32)?,
    );
    Ok((BankFile { tensors, metadata }, labels))
}

/// Diarizes one recording and writes its file set under `set_dir`, unless it is already there.
fn export_recording(
    backend: &mut SpeakrsBackend,
    rec: &Recording,
    (set_dir, key_id): (&Path, &str),
    step_s: f64,
) -> Result<(), BoxError> {
    let path = |suffix: &str| {
        set_dir
            .join(&rec.dataset)
            .join(format!("{}.{suffix}", rec.id))
    };
    let names = ["safetensors", "rows.jsonl", "rttm", "full.rttm", "hyp.json"];
    let present = names.iter().filter(|s| path(s).is_file()).count();
    if present == names.len() {
        eprintln!("{} {}: already there", rec.dataset, rec.id);
        return Ok(());
    }
    if present != 0 {
        return Err(format!(
            "{} {}: a partial file set exists; never overwritten",
            rec.dataset, rec.id
        )
        .into());
    }
    let audio = read_wav(&rec.audio)?;
    eprintln!(
        "{} {}: diarizing {:.0} s",
        rec.dataset,
        rec.id,
        audio.len() as f64 / SAMPLE_RATE as f64
    );
    let result = backend.diarize_full(&audio)?;
    let metadata = [
        ("schema", ROWS_SCHEMA),
        ("key_id", key_id),
        ("recording_id", &rec.id),
        ("recording_sha256", &rec.sha256),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_owned(), v.to_owned()))
    .collect();
    let (file, labels) = chunk_file(&result, step_s, metadata)?;
    let rows: Vec<Value> = labels
        .iter()
        .enumerate()
        .map(|(i, label)| {
            json!({
                "row": i, "kind": "chunk", "key_id": key_id, "dataset": rec.dataset, "split": rec.split,
                "recording_id": rec.id, "recording_sha256": rec.sha256, "sys_speaker": label,
                "participant_id": null, "ref_speaker": null,
            })
        })
        .collect();
    validate_rows(&rows, &file, "centroids", false)?;
    let (excl, full) = (turns(&result.exclusive_segments), turns(&result.segments));
    // The tensor file goes last: its presence is what "already computed" means to the next run.
    write_new(&path("rows.jsonl"), &rows_jsonl(&rows)?)?;
    write_new(&path("rttm"), rttm(&rec.id, &excl).as_bytes())?;
    write_new(&path("full.rttm"), rttm(&rec.id, &full).as_bytes())?;
    write_new(
        &path("hyp.json"),
        &hyp(rec, audio.len() as f64 / SAMPLE_RATE as f64, &excl)?,
    )?;
    write_new(&path("safetensors"), &file.to_bytes()?)?;
    Ok(())
}

const fn mode_of(mode: ModeArg) -> Mode {
    match mode {
        ModeArg::Cpu => Mode::Cpu,
        ModeArg::Cuda => Mode::Cuda,
        ModeArg::CudaFast => Mode::CudaFast,
    }
}

const fn math_of(math: MathArg) -> Math {
    match math {
        MathArg::Fp32 => Math::Fp32,
        MathArg::Tf32 => Math::Tf32,
    }
}

/// The models, loaded as the engine loads them (no ledger: the run owns the card it was given).
fn load_models(models_dir: &Path, mode: Mode, math: Math) -> Result<SpeakrsBackend, BoxError> {
    let spec = LoadSpec {
        model: ModelId::new("speakrs-community1"),
        dir: models_dir.to_path_buf(),
        mode,
        segmentation_math: math,
        embedding_math: math,
        graphs: false,
        tune_file: None,
        weights_bytes: 0,
        workspace_bytes: 0,
        residency: Residency::Pinned,
        stream_priority: StreamPriority::Default,
    };
    Ok(load(&spec, None, None)?.0)
}

/// The key document's provenance (not hashed).
fn provenance(code_commit: &str, tool: &str, mode: Mode) -> Value {
    json!({
        "code_commit": code_commit,
        "tool_version": format!("{tool}/{}", env!("CARGO_PKG_VERSION")),
        "host": std::env::consts::OS,
        "gpu": if matches!(mode, Mode::Cpu) { "none" } else { "cuda" },
        "created_utc": format!("unix:{}", std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs())),
        "licence": "AMI and ICSI: CC BY 4.0 (University of Edinburgh)",
        "attribution": "Audio and transcripts from the AMI Meeting Corpus (Carletta et al., 2005) and the ICSI Meeting Corpus (Janin et al., 2003), University of Edinburgh, CC BY 4.0",
    })
}

fn export(
    models_dir: &Path,
    recordings: &Path,
    bank_root: &Path,
    (mode, math): (ModeArg, MathArg),
    code_commit: &str,
) -> Result<(), BoxError> {
    let (mode, math) = (mode_of(mode), math_of(math));
    let recordings = read_recordings(recordings)?;
    let mut backend = load_models(models_dir, mode, math)?;
    let step_s = backend.capabilities().step_samples as f64 / SAMPLE_RATE as f64;
    let doc = key_document(
        identity(models_dir, mode, math, step_s)?,
        &STAGES,
        provenance(code_commit, "diar_bank", mode),
    )?;
    let key_id = doc["key_id"].as_str().ok_or("key_id")?.to_owned();
    let set_dir = bank_root.join("sets").join(&key_id);
    if !set_dir.join("KEY.json").is_file() {
        write_new(
            &set_dir.join("KEY.json"),
            (serde_json::to_string_pretty(&doc)? + "\n").as_bytes(),
        )?;
    }
    for rec in &recordings {
        export_recording(&mut backend, rec, (&set_dir, &key_id), step_s)?;
    }
    eprintln!("key set {key_id}; pin it with bank.py verify --write-manifest");
    Ok(())
}

fn main() -> Result<(), BoxError> {
    match Args::parse().command {
        Command::Export {
            models_dir,
            recordings,
            bank_root,
            mode,
            math,
            code_commit,
        } => export(
            &models_dir,
            &recordings,
            &bank_root,
            (mode, math),
            &code_commit,
        ),
        Command::Embed {
            models_dir,
            recordings,
            bank_root,
            items_dir,
            segmentation,
            mode,
            math,
            code_commit,
        } => {
            let backend = load_models(&models_dir, mode_of(mode), math_of(math))?;
            let run = embed::EmbedRun {
                models_dir: &models_dir,
                segmentation: &segmentation,
                items_dir: &items_dir,
                bank_root: &bank_root,
                mode: mode_of(mode),
                math: math_of(math).as_str(),
                code_commit: &code_commit,
            };
            embed::run(&run, backend, &read_recordings(&recordings)?)
        }
    }
}
