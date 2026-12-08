//! The CUDA backend on the real models against their Python oracles (the E-n leg, plan
//! section 5.3; thresholds of section 3.1 rows 7, 11, 12 and 14): toxic-bert's scores within
//! 2e-3, the ms-marco cross-encoder's logits within 2e-2, all-MiniLM-L6-v2's and
//! all-mpnet-base-v2's rows at cosine 0.9999 or better, GLiNER-PII's DeBERTa backbone at every
//! layer within [`GLINER_TOKEN_COSINE`] / [`GLINER_REL_L2`] (in the FP32 mode within
//! [`GLINER_FP32_TOKEN_COSINE`] / [`GLINER_FP32_REL_L2`]). Graph replays must equal the eager
//! pass bit for bit, and a batch of several passes must give each row what it gets alone.
//!
//! Runs only with `OT_ENCODER_REQUIRE_GPU=1` (then it fails rather than skips without a GPU or
//! the oracle files), never on GPU 0:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENCODER_REQUIRE_GPU=1 \
//! OT_ENCODER_REAL_DIR=<main checkout>/.claude/work/model-parity/encoder-real \
//! OT_ENCODER_RELPOS_DIR=<main checkout>/.claude/work/model-parity/encoder-relpos \
//!     cargo test -p ot-encoder --features kernels --test device_gpu -- --nocapture --test-threads 1
//! ```
//!
//! The MPNet and GLiNER oracles are `scripts/encoder_oracle/relpos_refs.py real`, checked
//! against `tests/fixtures/real-relpos/MANIFEST.sha256` before they are read.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::PathBuf;
use std::sync::Arc;

use ot_encoder::device::{CudaEncoder, EncoderDevice, Launch};
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::parity::{compare_outputs, oracle_output};
use ot_encoder::program::Precision;
use ot_encoder::{EncoderBackend, Output, TokenBatch};
use serde::Deserialize;

#[derive(Debug, Deserialize)]
struct Inputs {
    ids: Vec<Vec<u32>>,
    type_ids: Option<Vec<Vec<u32>>>,
    lengths: Vec<usize>,
    /// The snapshot the oracle ran; the GLiNER backbone's comes from [`gliner_mirror`].
    snapshot: Option<PathBuf>,
}

/// The device, or `None` when the leg was not asked for.
fn device() -> Option<Arc<EncoderDevice>> {
    if std::env::var("OT_ENCODER_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_ENCODER_REQUIRE_GPU=1 to run the CUDA encoder tests");
        return None;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    if visible.trim().is_empty()
        || visible
            .split(',')
            .any(|c| c.trim() == "0" || c.trim().parse::<u32>().is_err())
    {
        panic!("refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards, never GPU 0");
    }
    Some(EncoderDevice::open(0).unwrap())
}

/// A real model's oracle inputs as a batch, and its F16 export on `device`.
fn load(
    device: &Arc<EncoderDevice>,
    model: &str,
    launch: Launch,
) -> (CudaEncoder, TokenBatch, PathBuf) {
    load_from(
        device,
        ("OT_ENCODER_REAL_DIR", model),
        (launch, Precision::Fp16),
    )
}

/// The parity harness's work dir: `MODEL_PARITY_WORK`, else `<repo>/.claude/work/model-parity`.
fn parity_work() -> PathBuf {
    std::env::var_os("MODEL_PARITY_WORK").map_or_else(
        || {
            PathBuf::from(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/../../../.claude/work/model-parity"
            ))
        },
        PathBuf::from,
    )
}

/// The GLiNER-PII snapshot converted to safetensors in the parity work dir.
fn gliner_mirror() -> PathBuf {
    parity_work().join("mirror/gliner-pii")
}

/// The GLiNER-PII snapshot converted to safetensors (`scripts/model_parity/convert_for_mirror.py`:
/// knowledgator/gliner-pii-base-v1.0 at 61726e0a, values unchanged), and its weights' sha256.
const GLINER_SHA256: &str = "fb7c68d5e0e61d637a468f84a12267388e82a12ff0e6a055139e0d9d4b82f6e4";
/// all-mpnet-base-v2 at e8c3b32e: its `model.safetensors` blob.
const MPNET_SHA256: &str = "78c0197b6159d92658e319bc1d72e4c73a9a03dd03815e70e555c5ef05615658";

/// Fails unless `path` hashes to `sha`: the leg runs the pinned weights or none.
fn pinned(path: &std::path::Path, sha: &str) {
    use sha2::{Digest, Sha256};
    let got: String = Sha256::digest(std::fs::read(path).unwrap())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    assert_eq!(got, sha, "{}: not the pinned weights", path.display());
}

/// [`load`] from the directory `env` names, in `precision` (FP32 exports FP32 weights).
fn load_from(
    device: &Arc<EncoderDevice>,
    (env, model): (&str, &str),
    (launch, precision): (Launch, Precision),
) -> (CudaEncoder, TokenBatch, PathBuf) {
    let dir = PathBuf::from(std::env::var(env).unwrap()).join(model);
    let inputs: Inputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json")).unwrap()).unwrap();
    let (snapshot, repository, revision) = match &inputs.snapshot {
        Some(path) => (path.clone(), None, None),
        None => {
            pinned(&gliner_mirror().join("model.safetensors"), GLINER_SHA256);
            (
                gliner_mirror(),
                Some("knowledgator/gliner-pii-base-v1.0".to_string()),
                Some("61726e0ad791dcab3e29339bbec3ad42ded65641".to_string()),
            )
        }
    };
    let options = ExportOptions {
        dtype: match precision {
            Precision::Fp16 => WeightDtype::F16,
            Precision::Fp32 => WeightDtype::F32,
        },
        repository,
        revision,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&snapshot, &options).unwrap();
    let encoder =
        CudaEncoder::with_precision(Arc::clone(device), &exported, launch, precision).unwrap();
    let seq = inputs.ids.first().map_or(0, Vec::len);
    let flat = |rows: Vec<Vec<u32>>| rows.into_iter().flatten().collect::<Vec<u32>>();
    let batch = TokenBatch::padded(
        seq,
        flat(inputs.ids),
        inputs.type_ids.map(flat),
        inputs.lengths,
    )
    .unwrap();
    (encoder, batch, dir.join("outputs.safetensors"))
}

fn check(model: &str, logits: Option<f64>, scores: Option<f64>, cosine: Option<f64>) {
    let Some(device) = device() else {
        return;
    };
    let (graphs, batch, oracle) = load(&device, model, Launch::Graphs);
    let (eager, _, _) = load(&device, model, Launch::Eager);
    let first = graphs.run(&batch).unwrap();
    let replay = graphs.run(&batch).unwrap();
    assert_eq!(
        graphs.graphs().unwrap(),
        1,
        "{model}: one pass shape, one graph"
    );
    assert_eq!(
        first, replay,
        "{model}: the replay differs from the first run"
    );
    assert_eq!(
        eager.run(&batch).unwrap(),
        replay,
        "{model}: graphs differ from eager"
    );
    let want = oracle_output(&oracle, &replay, batch.lengths()).unwrap();
    let a = compare_outputs(&replay, &want).unwrap();
    eprintln!("{model}: {a:?}");
    let within = |got: Option<f64>, limit: Option<f64>| match (got, limit) {
        (Some(g), Some(l)) => g <= l,
        _ => true,
    };
    assert!(within(a.logits_abs, logits), "{model} logits: {a:?}");
    assert!(within(a.scores_abs, scores), "{model} scores: {a:?}");
    assert!(
        cosine.is_none_or(|c| a.min_cosine.is_some_and(|m| m >= c)),
        "{model} cosine: {a:?}"
    );
}

#[test]
fn toxic_bert_scores_within_the_plan_threshold() {
    check("toxic-bert", None, Some(2e-3), None);
}

#[test]
fn the_ms_marco_cross_encoder_logits_within_the_plan_threshold() {
    check("ms-marco-minilm", Some(2e-2), None, None);
}

#[test]
fn all_minilm_rows_reach_the_cosine_bar() {
    check("all-minilm-l6", None, None, Some(0.9999));
}

#[test]
fn a_batch_of_several_passes_gives_each_row_its_own_result() {
    let Some(device) = device() else {
        return;
    };
    let (model, batch, _) = load(&device, "all-minilm-l6", Launch::Graphs);
    // 70 rows cycling through the oracle's rows: passes of 64 and 8 rows (6 used) at bucket 64.
    let n = 70;
    let rows: Vec<Vec<u32>> = (0..n)
        .map(|i| {
            let r = i % batch.rows();
            batch.row_ids(r)[..batch.lengths()[r]].to_vec()
        })
        .collect();
    let pad = model.manifest().dims.pad_token_id;
    let big = TokenBatch::from_rows(&rows, None, pad).unwrap();
    let Output::Embeddings { dim, values } = model.run(&big).unwrap() else {
        panic!("embeddings expected");
    };
    assert_eq!(values.len(), n * dim);
    assert_eq!(model.graphs().unwrap(), 2, "two pass shapes");
    for r in 0..batch.rows() {
        let alone = TokenBatch::from_rows(&rows[r..=r], None, pad).unwrap();
        let Output::Embeddings { values: one, .. } = model.run(&alone).unwrap() else {
            panic!("embeddings expected");
        };
        for i in (r..n).step_by(batch.rows()) {
            let cos = ot_encoder::parity::row_cosines(&values[i * dim..(i + 1) * dim], &one, dim)
                .unwrap()[0];
            assert!(
                cos >= 0.999_99,
                "row {i}: cosine {cos} against row {r} alone"
            );
        }
    }
}

/// The relative-position oracles, checked against their committed manifest.
fn relpos_dir() -> PathBuf {
    use sha2::{Digest, Sha256};
    let dir = PathBuf::from(std::env::var("OT_ENCODER_RELPOS_DIR").unwrap());
    let listing = std::fs::read_to_string(
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/real-relpos/MANIFEST.sha256"),
    )
    .unwrap();
    for line in listing.lines() {
        let (sha, path) = line.split_once("  ").unwrap();
        let got: String = Sha256::digest(std::fs::read(dir.join(path)).unwrap())
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        assert_eq!(got, sha, "{path}: not the oracle the manifest names");
    }
    dir
}

/// Graphs, a replay and the eager pass of `model`'s oracle batch; the replay's output.
fn replay_matches_eager(
    device: &Arc<EncoderDevice>,
    model: &str,
    precision: Precision,
) -> (CudaEncoder, TokenBatch, PathBuf, Output) {
    let dir = ("OT_ENCODER_RELPOS_DIR", model);
    let (graphs, batch, oracle) = load_from(device, dir, (Launch::Graphs, precision));
    let (eager, _, _) = load_from(device, dir, (Launch::Eager, precision));
    let first = graphs.run(&batch).unwrap();
    let start = std::time::Instant::now();
    let replay = graphs.run(&batch).unwrap();
    let ms = start.elapsed().as_secs_f64() * 1e3;
    assert_eq!(
        first, replay,
        "{model}: the replay differs from the first run"
    );
    let start = std::time::Instant::now();
    let eager_out = eager.run(&batch).unwrap();
    let eager_ms = start.elapsed().as_secs_f64() * 1e3;
    assert_eq!(eager_out, replay, "{model}: graphs differ from eager");
    eprintln!(
        "{model}: {} rows, lengths {}..{}, {} graphs; replay {ms:.2} ms, eager {eager_ms:.2} ms",
        batch.rows(),
        batch.lengths().iter().min().unwrap(),
        batch.lengths().iter().max().unwrap(),
        graphs.graphs().unwrap(),
    );
    (graphs, batch, oracle, replay)
}

/// all-mpnet-base-v2 at e8c3b32e in the parity sets' Hub cache.
const MPNET_SNAPSHOT: &str = "hf-home/hub/models--sentence-transformers--all-mpnet-base-v2/snapshots/e8c3b32edf5434bc2275fc9bab85f82640a19130";

/// all-mpnet-base-v2's embeddings against `SentenceTransformer.encode`.
fn check_mpnet(model: &str) {
    let Some(device) = device() else {
        return;
    };
    relpos_dir();
    pinned(
        &parity_work().join(MPNET_SNAPSHOT).join("model.safetensors"),
        MPNET_SHA256,
    );
    let (_, batch, oracle, replay) = replay_matches_eager(&device, model, Precision::Fp16);
    let want = oracle_output(&oracle, &replay, batch.lengths()).unwrap();
    let a = compare_outputs(&replay, &want).unwrap();
    eprintln!("{model}: {a:?}");
    assert!(
        a.min_cosine.is_some_and(|m| m >= 0.9999),
        "{model} cosine: {a:?}"
    );
}

#[test]
fn all_mpnet_rows_at_the_128_token_window_reach_the_cosine_bar() {
    check_mpnet("mpnet-w128");
}

#[test]
fn all_mpnet_rows_at_its_384_token_limit_reach_the_cosine_bar() {
    check_mpnet("mpnet-w384");
}

/// GLiNER-PII's backbone, every layer at every valid token against `DebertaV2Model` FP32: the
/// smallest token cosine. Plan section 3.1's rule for a first leg, the measured agreement times
/// two: on GPU 1 (RTX 3080 Ti, 2026-12-06) the worst stage of both sets was the last layer of
/// `gliner-backbone`, 1 - 1.6e-6 (`gliner-long` 1 - 1.4e-6), so the bound is 1 - 4e-6.
const GLINER_TOKEN_COSINE: f64 = 0.999_996;
/// The relative L2 of every layer's valid tokens, measured × 2 as [`GLINER_TOKEN_COSINE`]: the
/// last layer measured 9.8e-4 (`gliner-backbone`) and 9.5e-4 (`gliner-long`).
const GLINER_REL_L2: f64 = 2e-3;

/// The FP32 mode's bounds, the measured agreement × 2 as above (GPU 1, 2026-12-06): the worst
/// stage of both sets was the last layer of `gliner-backbone`, relative L2 1.10e-6 (the FP16
/// backbone's 9.8e-4) and token cosine 1 - 2.4e-12.
const GLINER_FP32_REL_L2: f64 = 2.2e-6;
/// See [`GLINER_FP32_REL_L2`].
const GLINER_FP32_TOKEN_COSINE: f64 = 1.0 - 5e-12;

fn check_gliner(model: &str, precision: Precision) {
    let Some(device) = device() else {
        return;
    };
    relpos_dir();
    let (bound_rel, bound_cos) = match precision {
        Precision::Fp16 => (GLINER_REL_L2, GLINER_TOKEN_COSINE),
        Precision::Fp32 => (GLINER_FP32_REL_L2, GLINER_FP32_TOKEN_COSINE),
    };
    let (encoder, batch, oracle, replay) = replay_matches_eager(&device, model, precision);
    let want = oracle_output(&oracle, &replay, batch.lengths()).unwrap();
    let a = compare_outputs(&replay, &want).unwrap();
    eprintln!("{model} hidden: {a:?}");
    let (stages, _) = encoder.stages(&batch).unwrap();
    let file = ot_whisper::st::MappedSafetensors::open(&oracle).unwrap();
    let d = encoder.manifest().dims.hidden_size;
    assert_eq!(stages.len(), encoder.manifest().dims.num_layers + 1);
    for (name, ours) in &stages {
        let (shape, values) = file.f32(name).unwrap();
        let want = ot_encoder::runner::valid_tokens(&values, shape[1], batch.lengths(), d);
        let rel = ot_encoder::parity::compare_f32(ours, &want).unwrap().rel_l2;
        let cos = ot_encoder::parity::row_cosines(ours, &want, d)
            .unwrap()
            .into_iter()
            .fold(f64::INFINITY, f64::min);
        eprintln!("{model} {precision:?} {name:>7}: rel_l2 {rel:.3e}, min token cosine {cos:.10}");
        assert!(rel <= bound_rel, "{model} {name}: rel_l2 {rel:.3e}");
        assert!(cos >= bound_cos, "{model} {name}: token cosine {cos}");
    }
}

#[test]
fn the_gliner_backbone_tracks_deberta_v2_at_every_layer() {
    check_gliner("gliner-backbone", Precision::Fp16);
}

#[test]
fn the_fp32_gliner_backbone_tracks_deberta_v2_at_every_layer() {
    check_gliner("gliner-backbone", Precision::Fp32);
    check_gliner("gliner-long", Precision::Fp32);
}

#[test]
fn the_gliner_backbone_tracks_deberta_v2_past_its_linear_buckets() {
    // Rows of 134 to 147 tokens: |query - key| reaches past 128, the log buckets.
    check_gliner("gliner-long", Precision::Fp16);
}
