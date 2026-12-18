//! The tiny fixtures of `scripts/bench/encoder_oracle/tiny_bert.py` and `relpos_refs.py`, shared by
//! the CPU tests.

use std::path::{Path, PathBuf};

use ot_encoder::TokenBatch;
use ot_encoder::export::{ExportOptions, Exported, export_encoder};
use ot_encoder::manifest::WeightDtype;
use serde::Deserialize;

/// A test that may fail with any error.
pub(crate) type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The seven tiny models.
pub(crate) const TINY: [&str; 7] = [
    "bert-cls",
    "bert-ce",
    "bert-st",
    "roberta-cls",
    "roberta-st",
    "distilbert-cls",
    "distilbert-st",
];

/// The two tiny relative-attention models of `relpos_refs.py tiny`.
pub(crate) const RELPOS: [&str; 2] = ["mpnet-st", "deberta-gliner"];

/// The snapshot directory of one tiny model: a `relpos_refs.py` model if `name` is one of
/// [`RELPOS`], else a `tiny_bert.py` one.
pub(crate) fn tiny_dir(name: &str) -> PathBuf {
    let set = if RELPOS.contains(&name) {
        "tests/fixtures/tiny-relpos"
    } else {
        "tests/fixtures/tiny"
    };
    Path::new(env!("CARGO_MANIFEST_DIR")).join(set).join(name)
}

/// Export options for a fixture, which is not a Hub cache path.
pub(crate) fn options(name: &str, dtype: WeightDtype) -> ExportOptions {
    ExportOptions {
        dtype,
        repository: Some(format!("ot-encoder-fixtures/{name}")),
        revision: Some("tiny_bert.py".into()),
        license: "Apache-2.0".into(),
    }
}

/// One tiny model exported in memory at FP32.
pub(crate) fn export_tiny(name: &str) -> TestResult<Exported> {
    Ok(export_encoder(
        &tiny_dir(name),
        &options(name, WeightDtype::F32),
    )?)
}

/// `oracle/inputs.json`: padded ids, optional token types, valid lengths.
#[derive(Debug, Deserialize)]
struct Inputs {
    ids: Vec<Vec<u32>>,
    type_ids: Option<Vec<Vec<u32>>>,
    lengths: Vec<usize>,
}

/// The batch a tiny model's oracle ran.
pub(crate) fn tiny_batch(name: &str) -> TestResult<TokenBatch> {
    let path = tiny_dir(name).join("oracle/inputs.json");
    let inputs: Inputs = serde_json::from_str(&std::fs::read_to_string(path)?)?;
    let seq = inputs.ids.first().map_or(0, Vec::len);
    let flat = |rows: Vec<Vec<u32>>| rows.into_iter().flatten().collect::<Vec<u32>>();
    Ok(TokenBatch::padded(
        seq,
        flat(inputs.ids),
        inputs.type_ids.map(flat),
        inputs.lengths,
    )?)
}
