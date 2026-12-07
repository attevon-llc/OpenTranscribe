//! The embedding metric of the parity sets (plan section 3.1, row 14: cosine per chunk).
//!
//! Element-wise agreement (relative L2, max-abs, ulp) is `ot_whisper::parity`'s and is used from
//! there; what it does not have is the per-row cosine an embedding is judged by.

use std::path::Path;

pub use ot_whisper::parity::{Agreement, ParityError, compare_f32};
use ot_whisper::st::MappedSafetensors;
use serde::Serialize;

use crate::backend::Output;

/// The cosine of every row pair of `ours` and `expected`, both `[rows][dim]`, in `f64`.
///
/// # Errors
///
/// [`ParityError::LengthMismatch`] when the two differ in length or are not whole rows of `dim`.
pub fn row_cosines(ours: &[f32], expected: &[f32], dim: usize) -> Result<Vec<f64>, ParityError> {
    if ours.len() != expected.len() || dim == 0 || !ours.len().is_multiple_of(dim) {
        return Err(ParityError::LengthMismatch {
            actual: ours.len(),
            expected: expected.len(),
        });
    }
    Ok(ours
        .chunks_exact(dim)
        .zip(expected.chunks_exact(dim))
        .map(|(a, b)| {
            let dot: f64 = a
                .iter()
                .zip(b)
                .map(|(x, y)| f64::from(*x) * f64::from(*y))
                .sum();
            let norm = |v: &[f32]| v.iter().map(|x| f64::from(*x).powi(2)).sum::<f64>().sqrt();
            dot / (norm(a) * norm(b)).max(f64::MIN_POSITIVE)
        })
        .collect())
}

/// How a model's output agrees with an expected one: the largest `|Δ|` of the logits and of
/// the scores for a classifier, the smallest row cosine for an embedding model, the smallest
/// token cosine and the relative L2 for a backbone's hidden states.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct HeadAgreement {
    /// Largest `|Δ|` of the logits.
    pub logits_abs: Option<f64>,
    /// Largest `|Δ|` of the activated scores.
    pub scores_abs: Option<f64>,
    /// Smallest cosine over the rows (over the tokens for hidden states).
    pub min_cosine: Option<f64>,
    /// Relative L2 of the hidden states.
    pub rel_l2: Option<f64>,
}

/// Compares two outputs of the same head.
///
/// # Errors
///
/// [`ParityError::LengthMismatch`] when the outputs differ in kind or length.
pub fn compare_outputs(ours: &Output, want: &Output) -> Result<HeadAgreement, ParityError> {
    match (ours, want) {
        (
            Output::Scores { logits, scores, .. },
            Output::Scores {
                logits: l,
                scores: s,
                ..
            },
        ) => Ok(HeadAgreement {
            logits_abs: Some(compare_f32(logits, l)?.max_abs),
            scores_abs: Some(compare_f32(scores, s)?.max_abs),
            min_cosine: None,
            rel_l2: None,
        }),
        (Output::Embeddings { dim, values }, Output::Embeddings { values: v, .. }) => {
            let min = row_cosines(values, v, *dim)?
                .into_iter()
                .fold(f64::INFINITY, f64::min);
            Ok(HeadAgreement {
                logits_abs: None,
                scores_abs: None,
                min_cosine: Some(min),
                rel_l2: None,
            })
        }
        (Output::Tokens { dim, values }, Output::Tokens { values: v, .. }) => {
            let min = row_cosines(values, v, *dim)?
                .into_iter()
                .fold(f64::INFINITY, f64::min);
            Ok(HeadAgreement {
                logits_abs: None,
                scores_abs: None,
                min_cosine: Some(min),
                rel_l2: Some(compare_f32(values, v)?.rel_l2),
            })
        }
        (Output::Frames { logits, .. }, Output::Frames { logits: l, .. }) => {
            let agreement = compare_f32(logits, l)?;
            Ok(HeadAgreement {
                logits_abs: Some(agreement.max_abs),
                scores_abs: None,
                min_cosine: None,
                rel_l2: Some(agreement.rel_l2),
            })
        }
        _ => Err(ParityError::LengthMismatch {
            actual: 0,
            expected: 0,
        }),
    }
}

/// The Python oracle's output in `outputs.safetensors` (`scripts/encoder_oracle/real_refs.py`:
/// `logits` and `scores`, or `embedding`; a CTC model's per-frame `logits`; `relpos_refs.py`: `hidden`, `[rows, seq, d]` padded,
/// of which the valid tokens of `lengths` are kept), shaped like `like`.
///
/// # Errors
///
/// A message when the file or a tensor cannot be read, or `hidden` is not `[rows, seq, d]`.
pub fn oracle_output(path: &Path, like: &Output, lengths: &[usize]) -> Result<Output, String> {
    let file = MappedSafetensors::open(path).map_err(|e| e.to_string())?;
    let get = |name: &str| file.f32(name).map(|(_, v)| v).map_err(|e| e.to_string());
    Ok(match like {
        Output::Scores { labels, .. } => Output::Scores {
            labels: labels.clone(),
            logits: get("logits")?,
            scores: get("scores")?,
        },
        Output::Embeddings { dim, .. } => Output::Embeddings {
            dim: *dim,
            values: get("embedding")?,
        },
        Output::Frames { vocab, .. } => Output::Frames {
            vocab: *vocab,
            logits: get("logits")?,
        },
        Output::Tokens { dim, .. } => {
            let (shape, values) = file.f32("hidden").map_err(|e| e.to_string())?;
            let [rows, seq, d] = shape[..] else {
                return Err(format!("hidden has shape {shape:?}, not [rows, seq, d]"));
            };
            if d != *dim || rows != lengths.len() {
                return Err(format!(
                    "hidden is {shape:?} for {} rows of width {dim}",
                    lengths.len()
                ));
            }
            Output::Tokens {
                dim: d,
                values: crate::runner::valid_tokens(&values, seq, lengths, d),
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parallel_rows_score_one_and_orthogonal_rows_zero() {
        let got = row_cosines(&[1.0, 0.0, 2.0, 2.0], &[3.0, 0.0, -1.0, 1.0], 2).unwrap();
        assert_eq!(got, vec![1.0, 0.0]);
        assert!(row_cosines(&[1.0, 0.0, 1.0], &[1.0, 0.0, 1.0], 2).is_err());
    }
}
