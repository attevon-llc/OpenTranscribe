//! The bench's JSON in and out: token ids in the oracle's `inputs.json` form, outputs per row.

use std::path::Path;

use ot_encoder::{Output, TokenBatch};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::BenchError;

/// `{"ids": [[...]], "type_ids"?: [[...]], "lengths"?: [...]}`, as
/// `scripts/bench/encoder_oracle/*.py` writes `inputs.json`.
#[derive(Debug, Deserialize)]
struct IdsFile {
    ids: Vec<Vec<u32>>,
    type_ids: Option<Vec<Vec<u32>>>,
    lengths: Option<Vec<usize>>,
}

/// Reads a batch: padded rows with lengths, or unpadded rows padded with `pad`.
pub(crate) fn read_batch(path: &Path, pad: u32) -> Result<TokenBatch, BenchError> {
    let input = |message: String| BenchError::Input {
        path: path.to_path_buf(),
        message,
    };
    let text = std::fs::read_to_string(path).map_err(|e| input(e.to_string()))?;
    let file: IdsFile = serde_json::from_str(&text).map_err(|e| input(e.to_string()))?;
    Ok(match file.lengths {
        Some(lengths) => {
            let seq = file.ids.first().map_or(0, Vec::len);
            let flat = |rows: Vec<Vec<u32>>| rows.into_iter().flatten().collect::<Vec<u32>>();
            TokenBatch::padded(seq, flat(file.ids), file.type_ids.map(flat), lengths)?
        }
        None => TokenBatch::from_rows(&file.ids, file.type_ids.as_deref(), pad)?,
    })
}

/// The output as JSON with one array per row.
pub(crate) fn output_json(output: &Output, rows: usize) -> Value {
    let split = |values: &[f32]| -> Vec<Vec<f32>> {
        let width = values.len() / rows.max(1);
        values.chunks(width.max(1)).map(<[f32]>::to_vec).collect()
    };
    match output {
        Output::Scores {
            labels,
            logits,
            scores,
        } => json!({
            "kind": "scores",
            "labels": labels,
            "logits": split(logits),
            "scores": split(scores),
        }),
        Output::Tokens { dim, values } => json!({
            "kind": "tokens",
            "dim": dim,
            "tokens": values.len() / (*dim).max(1),
        }),
        Output::Embeddings { dim, values } => json!({
            "kind": "embeddings",
            "dim": dim,
            "embeddings": split(values),
        }),
        Output::Frames { vocab, logits } => json!({
            "kind": "frames",
            "vocab": vocab,
            "frames": logits.len() / (*vocab).max(1),
        }),
    }
}
