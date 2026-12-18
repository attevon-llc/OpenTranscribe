//! The GLiNER-PII oracle of `scripts/bench/encoder_oracle/gliner_refs.py` and the pinned weights,
//! shared by `span_gpu.rs` (the CUDA path) and `span_real.rs` (the host reference).

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers: a missing or altered oracle must fail the test"
)]

use std::path::PathBuf;

use ot_encoder::export::{ExportOptions, Exported, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::span::{SpanBatch, SpanScores};
use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;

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

/// The GLiNER-PII snapshot converted to safetensors (`convert_for_mirror.py`, values unchanged)
/// and its weights' sha256, as `tests/device_gpu.rs` pins them.
const GLINER_SHA256: &str = "fb7c68d5e0e61d637a468f84a12267388e82a12ff0e6a055139e0d9d4b82f6e4";

#[derive(Clone, Deserialize)]
pub(crate) struct Row {
    pub words: Vec<(usize, usize)>,
    pub input_ids: Vec<u32>,
    pub words_mask: Vec<usize>,
}

#[derive(Deserialize)]
pub(crate) struct Case {
    pub rows: Vec<Row>,
    pub max_width: usize,
}

fn sha256(path: &std::path::Path) -> String {
    use sha2::{Digest, Sha256};
    Sha256::digest(std::fs::read(path).unwrap())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// The pinned mirror, exported at `dtype`.
pub(crate) fn model(dtype: WeightDtype) -> Exported {
    let dir = gliner_mirror();
    assert_eq!(
        sha256(&dir.join("model.safetensors")),
        GLINER_SHA256,
        "not the pinned weights"
    );
    let options = ExportOptions {
        dtype,
        repository: Some("knowledgator/gliner-pii-base-v1.0".into()),
        revision: Some("61726e0ad791dcab3e29339bbec3ad42ded65641".into()),
        license: "Apache-2.0".into(),
    };
    export_encoder(&dir, &options).unwrap()
}

/// A case's oracle, after checking its files against the committed manifest.
pub(crate) fn case(name: &str) -> (Case, Vec<f32>) {
    let root = PathBuf::from(std::env::var("OT_GLINER_REFS_DIR").unwrap());
    let manifest = std::fs::read_to_string(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../ot-engine-text/tests/fixtures/gliner_refs.sha256"
    ))
    .unwrap();
    for file in ["inputs.json", "outputs.safetensors"] {
        let rel = format!("{name}/{file}");
        let want = manifest
            .lines()
            .find_map(|l| {
                l.split_once("  ")
                    .filter(|(_, p)| *p == rel)
                    .map(|(s, _)| s)
            })
            .unwrap_or_else(|| panic!("{rel} is not in the manifest"));
        assert_eq!(
            sha256(&root.join(&rel)),
            want,
            "{rel}: regenerate with gliner_refs.py"
        );
    }
    let dir = root.join(name);
    let case: Case =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json")).unwrap()).unwrap();
    let logits = MappedSafetensors::open(&dir.join("outputs.safetensors"))
        .unwrap()
        .f32("logits")
        .unwrap()
        .1;
    (case, logits)
}

/// `words_mask` (1-based word of each first sub-token, 0 elsewhere) as word starts.
pub(crate) fn batch(case: &Case) -> SpanBatch {
    let rows = case
        .rows
        .iter()
        .map(|r| {
            let mut starts = vec![None; r.words.len()];
            for (t, &w) in r.words_mask.iter().enumerate() {
                if w > 0 {
                    starts[w - 1] = Some(t);
                }
            }
            (r.input_ids.clone(), starts)
        })
        .collect();
    SpanBatch::new(rows, 0).unwrap()
}

pub(crate) fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + (-x).exp())
}

/// The largest and mean |Δ| over every valid span and label of `got` against the logits of
/// the first `got.len()` rows.
pub(crate) fn compare(name: &str, case: &Case, got: &[SpanScores], logits: &[f32]) -> (f32, f64) {
    let (mut worst, mut sum, mut n, mut at) = (0.0f32, 0.0f64, 0usize, 0usize);
    let k = case.max_width;
    for (r, (scores, row)) in got.iter().zip(&case.rows).enumerate() {
        let (words, c) = (row.words.len(), scores.classes);
        assert_eq!(
            (scores.words, scores.max_width),
            (words, k),
            "{name} row {r}"
        );
        let want = &logits[at..at + words * k * c];
        at += words * k * c;
        for s in 0..words {
            for w in 0..k.min(words - s) {
                for class in 0..c {
                    let i = (s * k + w) * c + class;
                    let d = (scores.probs[i] - sigmoid(want[i])).abs();
                    worst = worst.max(d);
                    sum += f64::from(d);
                    n += 1;
                }
            }
        }
    }
    assert!(
        got.len() < case.rows.len() || at == logits.len(),
        "{name}: every oracle logit belongs to a row"
    );
    (worst, sum / n.max(1) as f64)
}
