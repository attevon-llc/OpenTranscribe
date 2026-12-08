//! GLiNER-PII end to end against v0.7.0's Python: gliner 0.2.30 through Presidio 2.2.366's
//! `GLiNERRecognizer` in the app's analyzer (`scripts/pii_oracle/dump_patterns.py --gliner
//! real`, CPU FP32, the extra labels sorted as ot-pii sorts them).
//!
//! - `the_text_side_feeds_the_model_what_gliner_feeds_it` (CPU): the words, token ids and first
//!   sub-tokens of every oracle row of `scripts/encoder_oracle/gliner_refs.py`, exactly.
//! - `gliner_calls_and_the_analyzer_match_python_on_the_gpu` (GPU 1): every recorded
//!   `predict_entities` call of PII-300, PII-ADV, Nemotron-PII and baseline-3 (both transcript
//!   sources) through [`GlinerModel`] on [`CudaSpan`], and every chunk through `Text.DetectPii`'s
//!   backend (`PresidioPii`: `ot-spacy`, the recognizers, and GLiNER through RF-T2's `SpanNer`
//!   adapter) on the same model. Spans, labels and offsets must be identical; a span may differ
//!   only where the oracle's score is within `SCORE_ABS` of the threshold (or where it wins or
//!   loses an overlap against such a span), and two rows may trade places only where Presidio's
//!   score sort puts them and their Python scores are within `2 · SCORE_ABS`; every score within
//!   `SCORE_ABS` (plan section 3.1 row 11).
//!
//! `OT_GLINER_DUMP_DIR=<dir>` writes every call's spans with their score bits to
//! `<dir>/<set>.tsv`, so a change on the device side can be compared bit for bit.
//! The model is the engine's: the pinned set registered with `native::EncoderPool::add_span` on
//! the card's `CudaPlacement` (FP32 backbone, `native::placement::GLINER_PRECISION`).
//! `OT_GLINER_PRECISION=fp16` runs a `CudaSpan` with the FP16 backbone against the same bound.
//!
//! Third-party text stays outside git: the sets are read from
//! `<main checkout>/.claude/work/model-parity/gliner-real/` (or `$OT_GLINER_REAL_DIR`), checked
//! against `tests/fixtures/gliner_real.sha256`. Both tests are ignored by default:
//!
//! ```text
//! OT_GLINER_REFS_DIR=<main checkout>/.claude/work/model-parity/gliner-refs \
//!     cargo test --release -p ot-engine-text --test gliner_parity -- --ignored --nocapture \
//!     the_text_side
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//!     cargo test --release -p ot-engine-text --features kernels --test gliner_parity -- \
//!     --ignored --nocapture gliner_calls
//! ```

#![expect(
    clippy::unwrap_used,
    reason = "test helpers: a missing or altered oracle must fail the test"
)]

use std::path::{Path, PathBuf};

use ot_encoder::export::{ExportOptions, Exported, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_engine_text::backend::ModelInfo;
use ot_engine_text::gliner::GlinerModel;
use serde::Deserialize;
use sha2::{Digest, Sha256};

/// knowledgator/gliner-pii-base-v1.0 at the pinned revision: the text side's snapshot.
const SNAPSHOT: &str = "huggingface/hub/\
                        models--knowledgator--gliner-pii-base-v1.0/snapshots/\
                        61726e0ad791dcab3e29339bbec3ad42ded65641";
/// Its `tokenizer.json` (`model_parity_sets.json`, `convert.json` of the mirror).
const TOKENIZER_SHA256: &str = "ee028763434d18611c1c36356ea1d050e90a9fa94ede57fac48b39f85f818ad1";
/// The weights converted to safetensors, values unchanged (`convert_for_mirror.py`).
const MIRROR: &str = "mirror/gliner-pii";

/// The app's model cache: `MODEL_CACHE_DIR`, else `<repo>/models`.
fn models_dir() -> PathBuf {
    std::env::var_os("MODEL_CACHE_DIR").map_or_else(
        || PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../../models")),
        PathBuf::from,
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

fn snapshot() -> PathBuf {
    models_dir().join(SNAPSHOT)
}

fn mirror() -> PathBuf {
    parity_work().join(MIRROR)
}
const WEIGHTS_SHA256: &str = "fb7c68d5e0e61d637a468f84a12267388e82a12ff0e6a055139e0d9d4b82f6e4";

fn sha256(path: &Path) -> String {
    Sha256::digest(std::fs::read(path).unwrap())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// What the model's replies report.
fn info() -> ModelInfo {
    ModelInfo {
        id: "knowledgator/gliner-pii-base-v1.0".into(),
        revision: "61726e0ad791dcab3e29339bbec3ad42ded65641".into(),
    }
}

/// The pinned weights, exported at `dtype`.
fn weights(dtype: WeightDtype) -> Exported {
    let dir = mirror();
    assert_eq!(sha256(&dir.join("model.safetensors")), WEIGHTS_SHA256);
    assert_eq!(sha256(&snapshot().join("tokenizer.json")), TOKENIZER_SHA256);
    let options = ExportOptions {
        dtype,
        repository: Some("knowledgator/gliner-pii-base-v1.0".into()),
        revision: Some("61726e0ad791dcab3e29339bbec3ad42ded65641".into()),
        license: "Apache-2.0".into(),
    };
    export_encoder(&dir, &options).unwrap()
}

#[derive(Deserialize)]
struct RefsRow {
    text: String,
    words: Vec<(usize, usize)>,
    input_ids: Vec<u32>,
    words_mask: Vec<usize>,
}

#[derive(Deserialize)]
struct RefsCase {
    labels: Vec<String>,
    rows: Vec<RefsRow>,
}

#[test]
#[ignore = "needs the GLiNER-PII snapshot, its mirror and the gliner_refs.py oracle outside git"]
fn the_text_side_feeds_the_model_what_gliner_feeds_it() {
    let exported = weights(WeightDtype::F32);
    let host = ot_encoder::reference::gliner::HostSpan::new(&exported).unwrap();
    let model = GlinerModel::new(&snapshot(), info(), Box::new(host)).unwrap();
    let root = PathBuf::from(std::env::var("OT_GLINER_REFS_DIR").unwrap());
    let manifest = std::fs::read_to_string(
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/gliner_refs.sha256"),
    )
    .unwrap();
    let mut rows = 0;
    for name in ["pii", "e21", "edge"] {
        let rel = format!("{name}/inputs.json");
        assert!(
            manifest.contains(&format!("{}  {rel}", sha256(&root.join(&rel)))),
            "{rel} is not the recorded file"
        );
        let case: RefsCase =
            serde_json::from_str(&std::fs::read_to_string(root.join(&rel)).unwrap()).unwrap();
        for (r, row) in case.rows.iter().enumerate() {
            let got = model.encode(&row.text, &case.labels).unwrap().unwrap();
            let words: Vec<(usize, usize)> = got.words.iter().map(|w| (w.start, w.end)).collect();
            assert_eq!(words, row.words, "{name} row {r}: words");
            assert_eq!(got.ids, row.input_ids, "{name} row {r}: token ids");
            let mut mask = vec![0usize; got.ids.len()];
            for (w, t) in got.starts.iter().enumerate() {
                if let Some(t) = t {
                    mask[*t] = w + 1;
                }
            }
            assert_eq!(mask, row.words_mask, "{name} row {r}: first sub-tokens");
            rows += 1;
        }
    }
    eprintln!("{rows} rows: words, token ids and first sub-tokens identical");
}

#[cfg(feature = "kernels")]
#[path = "gliner_parity/gpu.rs"]
mod gpu;
