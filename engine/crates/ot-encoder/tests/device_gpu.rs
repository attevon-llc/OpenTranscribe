//! The CUDA backend on the real models against their Python oracles (the E-n leg, plan
//! section 5.3; thresholds of section 3.1 rows 7, 12 and 14): toxic-bert's scores within 2e-3,
//! the ms-marco cross-encoder's logits within 2e-2, all-MiniLM-L6-v2's and all-mpnet-base-v2's
//! rows at cosine 0.9999 or better. Graph replays must equal the eager pass bit for bit, and a batch of several passes
//! must give each row what it gets alone.
//!
//! Runs only with `OT_ENCODER_REQUIRE_GPU=1` (then it fails rather than skips without a GPU or
//! the oracle files), never on GPU 0:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENCODER_REQUIRE_GPU=1 \
//! OT_ENCODER_REAL_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/encoder-real \
//! OT_ENCODER_RELPOS_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/encoder-relpos \
//!     cargo test -p ot-encoder --features kernels --test device_gpu -- --nocapture --test-threads 1
//! ```
//!
//! The MPNet oracle is `scripts/encoder_oracle/relpos_refs.py real`, checked against
//! `tests/fixtures/real-relpos/MANIFEST.sha256` before it is read.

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
use ot_encoder::{EncoderBackend, Output, TokenBatch};
use serde::Deserialize;

#[derive(Debug, Deserialize)]
struct Inputs {
    ids: Vec<Vec<u32>>,
    type_ids: Option<Vec<Vec<u32>>>,
    lengths: Vec<usize>,
    snapshot: PathBuf,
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
    load_from(device, ("OT_ENCODER_REAL_DIR", model), launch)
}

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

/// [`load`] from the directory `env` names.
fn load_from(
    device: &Arc<EncoderDevice>,
    (env, model): (&str, &str),
    launch: Launch,
) -> (CudaEncoder, TokenBatch, PathBuf) {
    let dir = PathBuf::from(std::env::var(env).unwrap()).join(model);
    let inputs: Inputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json")).unwrap()).unwrap();
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: None,
        revision: None,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options).unwrap();
    let encoder = CudaEncoder::new(Arc::clone(device), &exported, launch).unwrap();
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
    let want = oracle_output(&oracle, &replay).unwrap();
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
) -> (CudaEncoder, TokenBatch, PathBuf, Output) {
    let (graphs, batch, oracle) =
        load_from(device, ("OT_ENCODER_RELPOS_DIR", model), Launch::Graphs);
    let (eager, _, _) = load_from(device, ("OT_ENCODER_RELPOS_DIR", model), Launch::Eager);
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
const MPNET_SNAPSHOT: &str = "/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/hf-home/hub/models--sentence-transformers--all-mpnet-base-v2/snapshots/e8c3b32edf5434bc2275fc9bab85f82640a19130";

/// all-mpnet-base-v2's embeddings against `SentenceTransformer.encode`.
fn check_mpnet(model: &str) {
    let Some(device) = device() else {
        return;
    };
    relpos_dir();
    pinned(
        &PathBuf::from(MPNET_SNAPSHOT).join("model.safetensors"),
        MPNET_SHA256,
    );
    let (_, _, oracle, replay) = replay_matches_eager(&device, model);
    let want = oracle_output(&oracle, &replay).unwrap();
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
