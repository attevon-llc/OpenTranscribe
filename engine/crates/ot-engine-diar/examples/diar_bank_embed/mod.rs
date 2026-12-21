//! `diar_bank embed`: a `rust-embed` `speaker` key from an items plan, through the engine's own
//! `EmbedStage` on the loaded speakrs models.
//!
//! The windows are not chosen here: `scripts/bench/lite_parity/plan_items.py` (system turns) and
//! `scripts/bench/vendor_sim/timeline.py items` (simulated vendor turns) wrote them with the app's
//! `select_windows` into one `ot-vendor-items/v1` plan per recording. Each voiceprint item goes
//! through `EmbedStage::run`, the code `EmbedService.Embed` serves: the same span cutting, minimum
//! length, window rule, batching and pooling, on a runner over the backend `load` built. The only
//! things the service adds are the decode (the WAV here is 16 kHz mono PCM, which ffmpeg passes
//! through) and the gRPC framing.
//!
//! The key is the one `scripts/bench/speaker_bank/producers/rust_embed.py` writes for the same
//! segmentation, device and math (`speaker_embed` policy, `execution` = the mode), so a CPU run
//! (lite) and a CUDA run of one plan are two keys that `space.py` compares. Probe items are not
//! embedded: they are SX-4's, and a voiceprint path holds voiceprint items only.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, FairnessKey, JobCtx, JobId, JobSpec,
    Readiness, Stage,
};
use ot_engine_diar::bank::{
    BankFile, ROWS_SCHEMA, Tensor, TensorData, key_document, rows_jsonl, sha256_hex,
    speaker_embed_policy_v1, validate_rows, write_new,
};
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::load::Mode;
use ot_engine_diar::speakrs_backend::SpeakrsBackend;
use ot_engine_diar::{EmbedItemSpec, EmbedJob, EmbedStage, HostPcm, Runner, RunnerConfig};
use serde_json::{Value, json};
use tokio_util::sync::CancellationToken;

use super::{BoxError, Recording, provenance, read_wav};

/// The plan schema both planners write.
const ITEMS_SCHEMA: &str = "ot-vendor-items/v1";
/// `models/community1.py` `REPOSITORY`: the embedding model's family in the Python key.
const REPOSITORY: &str = "pyannote/speaker-diarization-community-1";
/// No request bound: a plan's items are what the app would send, one recording at a time.
const MAX_WINDOWS_PER_REQUEST: usize = 1 << 20;

/// What one run embeds and where it writes.
pub(crate) struct EmbedRun<'a> {
    /// The provisioned speakrs model directory (its `wespeaker*` files are hashed into the key).
    pub(crate) models_dir: &'a Path,
    /// `system:<chunk key_id>` or `vendor-sim:<recipe slug>`: the key's segmentation.
    pub(crate) segmentation: &'a str,
    /// One `<recording_id>.items.json` per recording.
    pub(crate) items_dir: &'a Path,
    /// The bank root.
    pub(crate) bank_root: &'a Path,
    /// Execution mode and its math, as loaded.
    pub(crate) mode: Mode,
    /// `fp32` or `tf32`.
    pub(crate) math: &'a str,
    /// The commit recorded as provenance.
    pub(crate) code_commit: &'a str,
}

fn segmentation_identity(segmentation: &str) -> Result<Value, BoxError> {
    if let Some(key) = segmentation.strip_prefix("system:") {
        return Ok(json!({"kind": "system", "chunk_key_id": key}));
    }
    if let Some(recipe) = segmentation.strip_prefix("vendor-sim:") {
        return Ok(json!({"kind": "vendor-sim", "recipe": recipe, "items_schema": ITEMS_SCHEMA}));
    }
    Err(
        format!("segmentation must be system:<key_id> or vendor-sim:<slug>: {segmentation:?}")
            .into(),
    )
}

fn identity(run: &EmbedRun<'_>, revision: &str) -> Result<Value, BoxError> {
    let mut weights = serde_json::Map::new();
    let mut names: Vec<PathBuf> = std::fs::read_dir(run.models_dir)?
        .filter_map(Result::ok)
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n.starts_with("wespeaker") && n.ends_with(".safetensors"))
        })
        .collect();
    names.sort();
    for path in names {
        let name = path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("file name")?;
        weights.insert(
            name.to_owned(),
            Value::String(sha256_hex(&std::fs::read(&path)?)),
        );
    }
    if weights.is_empty() {
        return Err(format!(
            "no wespeaker*.safetensors under {}",
            run.models_dir.display()
        )
        .into());
    }
    let mut policy = speaker_embed_policy_v1();
    policy["normalisation"] = json!("l2");
    policy["math"] = json!(run.math);
    policy["execution"] = json!(if matches!(run.mode, Mode::Cpu) {
        "cpu"
    } else {
        "cuda"
    });
    Ok(json!({
        "producer": "rust-embed",
        "kind": "speaker",
        "embedding_model": {
            "name": "wespeaker-voxceleb-resnet34-LM-engine",
            "repository": format!("{REPOSITORY}/embedding"),
            "revision": revision,
            "weights_sha256": weights,
        },
        "segmentation": segmentation_identity(run.segmentation)?,
        "policy": policy,
    }))
}

/// The engine's admission and job context around one `EmbedStage` call.
struct Harness {
    runner: Runner,
    stage: EmbedStage,
    admission: Admission,
}

impl Harness {
    fn new(backend: SpeakrsBackend) -> Result<Self, BoxError> {
        let metrics = Arc::new(EngineMetrics::default());
        let readiness = Readiness::new();
        readiness.set_ready();
        let cfg = RunnerConfig {
            diar_queue_size: 1,
            embed_queue_size: 64,
            max_files_per_unit: 1,
            // The shipped profiles' `embed.max_windows_per_unit` (cpu and rtx3080ti-12g).
            max_windows_per_unit: 1,
            diar_queue_delay: Duration::ZERO,
            embed_queue_delay: Duration::ZERO,
            finish_workers: 1,
            finish_capacity: 1,
            backfill_min_share: 0.0,
            live_reserve: Duration::ZERO,
            live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
        };
        let runner = Runner::spawn(
            backend,
            cfg,
            Arc::clone(&metrics),
            readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )?;
        let stage = EmbedStage::new(
            runner.handle(),
            WindowRule::TileTo10s,
            1,
            MAX_WINDOWS_PER_REQUEST,
        );
        let admission = Admission::new(
            AdmissionLimits {
                max_audio_seconds_in_flight: 1.0e9,
                unknown_duration_s: 3600.0,
            },
            readiness,
            Arc::new(NoDeviceArena),
            metrics,
        );
        Ok(Self {
            runner,
            stage,
            admission,
        })
    }

    async fn embed(
        &self,
        pcm: Arc<dyn HostPcm>,
        items: Vec<EmbedItemSpec>,
        seconds: f64,
    ) -> Result<ot_engine_diar::EmbedDone, BoxError> {
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::new_v4(),
            class: Class::Backfill,
            fairness: FairnessKey([0; 16]),
            declared_duration: Some(AudioSeconds(seconds)),
            deadline: Duration::from_secs(24 * 3600),
            device_bytes: 0,
        };
        let permit = self
            .admission
            .try_admit(&spec)
            .map_err(|e| format!("admission: {e:?}"))?;
        let (ctx, _progress) = JobCtx::new(
            &spec,
            &permit,
            CancellationToken::new(),
            tokio::time::Instant::now() + spec.deadline,
        );
        let job = EmbedJob {
            pcm,
            items,
            request_gender: false,
        };
        Ok(self
            .stage
            .run(&ctx, job)
            .await
            .map_err(|e| format!("EmbedStage: {e:?}"))?)
    }
}

/// The plan's voiceprint items (`ot-vendor-items/v1`) and the sha256 of the file.
fn read_plan(dir: &Path, rec: &Recording) -> Result<(Value, String), BoxError> {
    let path = dir.join(format!("{}.items.json", rec.id));
    let bytes = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let plan: Value = serde_json::from_slice(&bytes)?;
    if plan["schema"] != ITEMS_SCHEMA || plan["recording_id"] != rec.id.as_str() {
        return Err(format!(
            "{}: not an {ITEMS_SCHEMA} plan of {}",
            path.display(),
            rec.id
        )
        .into());
    }
    Ok((plan, sha256_hex(&bytes)))
}

fn spans(item: &Value) -> Result<Vec<(f64, f64)>, BoxError> {
    item["windows"]
        .as_array()
        .ok_or("item without windows")?
        .iter()
        .map(|w| match (w[0].as_f64(), w[1].as_f64()) {
            (Some(a), Some(b)) => Ok((a, b)),
            _ => Err("a window is not [start, end]".into()),
        })
        .collect()
}

/// The key's file set of one recording: vectors, quality, windows used, and one row per vector.
fn speaker_file(
    plan: &Value,
    digest: &str,
    done: &ot_engine_diar::EmbedDone,
    head: (&str, &Recording),
) -> Result<(BankFile, Vec<Value>), BoxError> {
    let (key_id, rec) = head;
    let by_id: BTreeMap<&str, &Value> = plan["items"]
        .as_array()
        .ok_or("plan without items")?
        .iter()
        .filter_map(|i| i["item_id"].as_str().map(|id| (id, i)))
        .collect();
    let (mut flat, mut quality, mut used, mut rows) =
        (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    for result in &done.results {
        let Ok(pooled) = &result.outcome else {
            continue;
        };
        let item = by_id
            .get(result.id.as_str())
            .ok_or("a result for no item")?;
        let who = &plan["participants"][item["participant"].as_str().ok_or("participant")?];
        let speech: f64 = spans(item)?.iter().map(|(a, b)| b - a).sum();
        rows.push(json!({
            "row": rows.len(), "kind": "speaker", "key_id": key_id, "dataset": rec.dataset,
            "split": rec.split, "recording_id": rec.id, "recording_sha256": rec.sha256,
            "sys_speaker": who.get("sys_speaker").cloned().unwrap_or(Value::Null),
            "participant_id": who["participant_id"], "ref_speaker": null,
            "item_id": result.id, "item_kind": "voiceprint", "n_members": who["n_members"],
            "speech_s": (speech * 1000.0).round() / 1000.0,
            "map_purity": who.get("purity").cloned().unwrap_or(json!(1.0)),
            "items_sha256": digest, "flags": [],
        }));
        flat.extend_from_slice(&pooled.vector);
        quality.push(pooled.quality.unwrap_or(1.0));
        used.push(u16::try_from(pooled.windows_used).unwrap_or(u16::MAX));
    }
    let n = rows.len();
    let mut tensors = BTreeMap::new();
    tensors.insert(
        "vectors".to_owned(),
        Tensor::new(vec![n, 256], TensorData::F32(flat))?,
    );
    tensors.insert(
        "quality".to_owned(),
        Tensor::new(vec![n], TensorData::F32(quality))?,
    );
    tensors.insert(
        "windows_used".to_owned(),
        Tensor::new(vec![n], TensorData::U16(used))?,
    );
    let metadata = [
        ("schema", ROWS_SCHEMA),
        ("key_id", key_id),
        ("recording_id", &rec.id),
        ("recording_sha256", &rec.sha256),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_owned(), v.to_owned()))
    .collect();
    let file = BankFile { tensors, metadata };
    validate_rows(&rows, &file, "vectors", true)?;
    Ok((file, rows))
}

/// Embeds every recording's plan and writes the key set; a recording already written is skipped.
///
/// # Errors
///
/// A plan that is missing or malformed, a partial file set, or a failed embedding.
pub(crate) fn run(
    run: &EmbedRun<'_>,
    backend: SpeakrsBackend,
    recordings: &[Recording],
) -> Result<(), BoxError> {
    use ot_engine_diar::DiarBackend as _;
    let revision = backend.capabilities().model_revision.clone();
    let doc = key_document(
        identity(run, &revision)?,
        &["quality", "vectors", "windows_used"],
        provenance(run.code_commit, "diar_bank embed", run.mode),
    )?;
    let key_id = doc["key_id"].as_str().ok_or("key_id")?.to_owned();
    let set_dir = run.bank_root.join("sets").join(&key_id);
    if !set_dir.join("KEY.json").is_file() {
        write_new(
            &set_dir.join("KEY.json"),
            (serde_json::to_string_pretty(&doc)? + "\n").as_bytes(),
        )?;
    }
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()?;
    rt.block_on(async {
        let harness = Harness::new(backend)?;
        for rec in recordings {
            let path = |s: &str| set_dir.join(&rec.dataset).join(format!("{}.{s}", rec.id));
            let present = ["safetensors", "rows.jsonl"]
                .iter()
                .filter(|s| path(s).is_file())
                .count();
            match present {
                2 => {
                    eprintln!("{} {}: already there", rec.dataset, rec.id);
                    continue;
                }
                1 => {
                    return Err(format!(
                        "{} {}: a partial file set exists; never overwritten",
                        rec.dataset, rec.id
                    )
                    .into());
                }
                _ => {}
            }
            let (plan, digest) = read_plan(run.items_dir, rec)?;
            let items: Vec<EmbedItemSpec> = plan["items"]
                .as_array()
                .ok_or("plan without items")?
                .iter()
                .filter(|i| i["kind"] == "voiceprint")
                .map(|i| {
                    Ok(EmbedItemSpec {
                        id: i["item_id"].as_str().ok_or("item_id")?.to_owned(),
                        windows: spans(i)?,
                    })
                })
                .collect::<Result<_, BoxError>>()?;
            let audio = read_wav(&rec.audio)?;
            let seconds = audio.len() as f64 / 16_000.0;
            eprintln!(
                "{} {}: embedding {} items",
                rec.dataset,
                rec.id,
                items.len()
            );
            let pcm: Arc<dyn HostPcm> = Arc::new(audio);
            let done = harness.embed(pcm, items, seconds).await?;
            let (file, rows) = speaker_file(&plan, &digest, &done, (&key_id, rec))?;
            // The tensor file goes last: its presence is what "already computed" means.
            write_new(&path("rows.jsonl"), &rows_jsonl(&rows)?)?;
            write_new(&path("safetensors"), &file.to_bytes()?)?;
        }
        harness.runner.shutdown().await;
        Ok::<(), BoxError>(())
    })?;
    eprintln!("key set {key_id}; pin it with bank.py verify --write-manifest");
    Ok(())
}
