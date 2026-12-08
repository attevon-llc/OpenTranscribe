//! The FP32 host reference and the native CPU backend (RF-E6) on three real models against their production Python calls
//! (`scripts/encoder_oracle/real_refs.py`): toxic-bert's text-classification pipeline,
//! ms-marco-MiniLM-L-6-v2's `CrossEncoder.predict`, all-MiniLM-L6-v2's
//! `SentenceTransformer.encode`.
//!
//! The oracle outputs and the snapshots live outside git, so the test is ignored by default:
//!
//! ```text
//! OT_ENCODER_REAL_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/encoder-real \
//!     cargo test --locked -p ot-encoder --test reference_real -- --ignored
//! ```
//!
//! The outputs are checked against the committed `tests/fixtures/real/MANIFEST.sha256` first, so
//! a regenerated oracle cannot pass silently.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_encoder::cpu::{Compute, Cpu};
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::parity::row_cosines;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::{EncoderBackend, Output, TokenBatch};
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;
use sha2::{Digest, Sha256};

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// Logits and scores of the classifier and the cross-encoder (plan section 11.3).
const LOGIT_ABS: f64 = 1e-5;
/// Embedding cosine per row (plan section 11.3).
const COSINE: f64 = 0.999_999;

#[derive(Debug, Deserialize)]
struct Inputs {
    ids: Vec<Vec<u32>>,
    type_ids: Option<Vec<Vec<u32>>>,
    lengths: Vec<usize>,
    snapshot: PathBuf,
}

fn real_dir() -> TestResult<PathBuf> {
    let dir = std::env::var_os("OT_ENCODER_REAL_DIR")
        .ok_or("set OT_ENCODER_REAL_DIR to the real_refs.py output directory")?;
    let dir = PathBuf::from(dir);
    let listing = std::fs::read_to_string(
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/real/MANIFEST.sha256"),
    )?;
    for line in listing.lines() {
        let (sha, path) = line.split_once("  ").ok_or("malformed manifest line")?;
        let got: String = Sha256::digest(std::fs::read(dir.join(path))?)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if got != sha {
            return Err(format!("{path}: sha256 {got}, the manifest says {sha}").into());
        }
    }
    Ok(dir)
}

/// Both backends' outputs for `model`: the reference, then the CPU backend on one pool of the
/// host's cores and on a pool of one thread. The two CPU runs must be the same bits.
fn run(model: &str) -> TestResult<Vec<(&'static str, Output)>> {
    let dir = real_dir()?.join(model);
    let inputs: Inputs = serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: None,
        revision: None,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let host = HostEncoder::new(&exported)?;
    let (pool, one) = (
        Cpu::new(Arc::new(Compute::new(8)?)),
        Cpu::new(Arc::new(Compute::new(1)?)),
    );
    let (many, single) = (pool.encoder(&exported)?, one.encoder(&exported)?);
    let seq = inputs.ids.first().map_or(0, Vec::len);
    let flat = |rows: Vec<Vec<u32>>| rows.into_iter().flatten().collect::<Vec<u32>>();
    let batch = TokenBatch::padded(
        seq,
        flat(inputs.ids),
        inputs.type_ids.map(flat),
        inputs.lengths,
    )?;
    let (cpu, solo) = (many.run(&batch)?, single.run(&batch)?);
    assert_eq!(cpu, solo, "{model}: the pool size changes the output");
    Ok(vec![("ref", host.run(&batch)?), ("cpu", cpu)])
}

fn oracle(model: &str) -> TestResult<MappedSafetensors> {
    Ok(MappedSafetensors::open(
        &real_dir()?.join(model).join("outputs.safetensors"),
    )?)
}

fn check_abs(what: &str, ours: &[f32], want: &[f32]) -> TestResult {
    let agreement = compare_f32(ours, want)?;
    eprintln!("{what:>24}: max_abs {:.3e}", agreement.max_abs);
    if agreement.max_abs > LOGIT_ABS {
        return Err(format!("{what}: max |Δ| {:.3e} > {LOGIT_ABS:e}", agreement.max_abs).into());
    }
    Ok(())
}

fn check_scores(model: &str) -> TestResult {
    let want = oracle(model)?;
    for (backend, output) in run(model)? {
        let Output::Scores { logits, scores, .. } = output else {
            return Err(format!("{model}: not a classifier").into());
        };
        check_abs(
            &format!("{model} {backend} logits"),
            &logits,
            &want.f32("logits")?.1,
        )?;
        check_abs(
            &format!("{model} {backend} scores"),
            &scores,
            &want.f32("scores")?.1,
        )?;
    }
    Ok(())
}

#[test]
#[ignore = "needs OT_ENCODER_REAL_DIR and the model caches (scripts/encoder_oracle/real_refs.py)"]
fn toxic_bert_matches_the_text_classification_pipeline() -> TestResult {
    check_scores("toxic-bert")
}

#[test]
#[ignore = "needs OT_ENCODER_REAL_DIR and the model caches (scripts/encoder_oracle/real_refs.py)"]
fn ms_marco_cross_encoder_matches_predict() -> TestResult {
    check_scores("ms-marco-minilm")
}

#[test]
#[ignore = "needs OT_ENCODER_REAL_DIR and the model caches (scripts/encoder_oracle/real_refs.py)"]
fn all_minilm_matches_sentence_transformers_encode() -> TestResult {
    let want = oracle("all-minilm-l6")?;
    for (backend, output) in run("all-minilm-l6")? {
        let Output::Embeddings { dim, values } = output else {
            return Err("all-minilm-l6: not an embedding model".into());
        };
        for (r, cosine) in row_cosines(&values, &want.f32("embedding")?.1, dim)?
            .into_iter()
            .enumerate()
        {
            eprintln!("all-minilm-l6 {backend} row {r}: cosine {cosine:.9}");
            assert!(
                cosine >= COSINE,
                "{backend} row {r}: cosine {cosine} < {COSINE}"
            );
        }
    }
    Ok(())
}
