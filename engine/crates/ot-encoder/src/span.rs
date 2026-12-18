//! GLiNER's span model on top of the encoder ([`Head::Span`](crate::head::Head::Span)): its input, its output and the
//! one trait its host reference and CUDA path implement.
//!
//! gliner 0.2.30 `UniEncoderSpanModel.forward` for one text, as `predict_entities` runs it
//! (`modeling/base.py`, `modeling/utils.py`, `modeling/layers.py`, `modeling/span_rep.py`):
//!
//! 1. the backbone's last hidden state `X` of the prompt and text tokens;
//! 2. **labels:** the rows of `X` at every `<<ENT>>` token (`extract_prompt_features`,
//!    `embed_ent_token = true`), in order, through `prompt_rep_layer`
//!    (`Linear d→4d`, ReLU, `Linear 4d→d`);
//! 3. **words:** the row of `X` at each word's first sub-token (`subtoken_pooling = first`; a
//!    word with no sub-token is zeros), through the BiLSTM (`LstmSeq2SeqEncoder`, `d/2` per
//!    direction, the row's word count as its length);
//! 4. **spans** (`SpanMarkerV0`): `project_start` and `project_end` of every word (each
//!    `d→4d→d`), then for the span `(s, s + k)`, `k < max_width`,
//!    `out_project(relu([start[s] ‖ end[s + k]]))` (`2d→4d→d`);
//! 5. **scores:** `span · label` for every span and label (`einsum("BLKD,BCD->BLKC")`), then the
//!    decoder's sigmoid.
//!
//! The first layer of `out_project` is linear in the concatenation, so `W·[a ‖ b] = W_a·a +
//! W_b·b`: both the host reference and the device compute `W_a·relu(start)` and
//! `W_b·relu(end)` once per word and add them per span, which is the same value as PyTorch's
//! product over the concatenation and `max_width / 2` times fewer multiplications there.
//!
//! Spans that run past the text (`s + k >= words`) are what PyTorch computes for span `(0, 0)`
//! (`span_idx * span_mask`) and the decoder drops (`_is_valid_span`); here their scores are 0.

use crate::TokenBatch;
use crate::error::EncoderError;
use crate::manifest::Manifest;

/// Texts for the span model: their token ids, and where each word's first sub-token is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SpanBatch {
    tokens: TokenBatch,
    words: Vec<Vec<Option<usize>>>,
}

impl SpanBatch {
    /// `rows` of `(ids, words)`: `words[w]` is the token index of word `w`'s first sub-token, or
    /// `None` for a word the tokenizer gave no token (`prepare_word_mask`), the words in text
    /// order; the ids are padded with `pad`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] for an empty batch or row, a word index past its row or not after
    /// the previous word's.
    pub fn new(rows: Vec<(Vec<u32>, Vec<Option<usize>>)>, pad: u32) -> Result<Self, EncoderError> {
        let mut ids = Vec::with_capacity(rows.len());
        let mut words = Vec::with_capacity(rows.len());
        for (r, (row_ids, row_words)) in rows.into_iter().enumerate() {
            let mut last = None;
            for &t in row_words.iter().flatten() {
                if t >= row_ids.len() || last.is_some_and(|l| t <= l) {
                    return Err(EncoderError::Shape(format!(
                        "row {r}: word token {t} past {} tokens or out of order",
                        row_ids.len()
                    )));
                }
                last = Some(t);
            }
            ids.push(row_ids);
            words.push(row_words);
        }
        if ids.is_empty() || ids.iter().any(Vec::is_empty) {
            return Err(EncoderError::Shape("an empty span batch or row".into()));
        }
        Ok(Self {
            tokens: TokenBatch::from_rows(&ids, None, pad)?,
            words,
        })
    }

    /// The rows of `parts` in order, as one batch (what a batching runner runs as one pass).
    ///
    /// # Errors
    ///
    /// As [`Self::new`], for no rows at all.
    pub fn concat(parts: &[&Self], pad: u32) -> Result<Self, EncoderError> {
        let rows = parts
            .iter()
            .flat_map(|b| {
                (0..b.len()).map(move |r| {
                    let len = b.tokens.lengths()[r];
                    (b.tokens.row_ids(r)[..len].to_vec(), b.words[r].clone())
                })
            })
            .collect();
        Self::new(rows, pad)
    }

    /// Rows in the batch.
    #[must_use]
    pub fn len(&self) -> usize {
        self.words.len()
    }

    /// Whether the batch has no rows (never, for a batch [`Self::new`] made).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.words.is_empty()
    }

    /// The longest row, in tokens.
    #[must_use]
    pub fn longest(&self) -> usize {
        self.tokens.lengths().iter().copied().max().unwrap_or(0)
    }

    /// The token ids.
    #[must_use]
    pub fn tokens(&self) -> &TokenBatch {
        &self.tokens
    }

    /// Word starts per row.
    #[must_use]
    pub(crate) fn words(&self) -> &[Vec<Option<usize>>] {
        &self.words
    }

    /// The positions of `class_token` in row `r`'s valid tokens, in order: its labels.
    #[must_use]
    pub(crate) fn label_tokens(&self, r: usize, class_token: u32) -> Vec<usize> {
        let len = self.tokens.lengths().get(r).copied().unwrap_or(0);
        self.tokens
            .row_ids(r)
            .iter()
            .take(len)
            .enumerate()
            .filter(|(_, id)| **id == class_token)
            .map(|(t, _)| t)
            .collect()
    }
}

/// The span probabilities of one text.
#[derive(Debug, Clone, PartialEq)]
pub struct SpanScores {
    /// Words in the text.
    pub words: usize,
    /// Span widths per start word (`max_width`).
    pub max_width: usize,
    /// Labels (the `<<ENT>>` tokens of the row).
    pub classes: usize,
    /// `[words][max_width][classes]` sigmoids of the scores; 0 for spans past the text.
    pub probs: Vec<f32>,
}

/// The span model: an encoder whose manifest has a [`Head::Span`](crate::head::Head::Span).
pub trait SpanBackend: Send + Sync {
    /// The model's manifest.
    fn manifest(&self) -> &Manifest;

    /// The span probabilities of every row of `batch`.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the batch does not fit the model or the backend fails.
    fn scores(&self, batch: &SpanBatch) -> Result<Vec<SpanScores>, EncoderError>;
}

/// `(max_width, class_token)` of a span model's manifest.
///
/// # Errors
///
/// [`EncoderError::Unsupported`] for any other head.
pub fn span_head(manifest: &Manifest) -> Result<(usize, u32), EncoderError> {
    match manifest.head {
        crate::head::Head::Span {
            max_width,
            class_token,
        } => Ok((max_width, class_token)),
        ref other => Err(EncoderError::Unsupported(format!(
            "{other:?} is not a span head"
        ))),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_batch_rejects_words_out_of_order_or_past_the_row() {
        assert!(SpanBatch::new(vec![(vec![1, 7, 8, 2], vec![Some(1), None, Some(2)])], 0).is_ok());
        assert!(SpanBatch::new(vec![(vec![1, 7, 2], vec![Some(2), Some(1)])], 0).is_err());
        assert!(SpanBatch::new(vec![(vec![1, 7, 2], vec![Some(3)])], 0).is_err());
        assert!(SpanBatch::new(vec![], 0).is_err());
    }

    #[test]
    fn concatenated_batches_keep_every_row_and_its_words() {
        let a = SpanBatch::new(vec![(vec![1, 7, 8, 2], vec![Some(1), None, Some(2)])], 0).unwrap();
        let b = SpanBatch::new(
            vec![(vec![1, 2], vec![]), (vec![1, 5, 6, 7, 2], vec![Some(3)])],
            0,
        )
        .unwrap();
        let both = SpanBatch::concat(&[&a, &b], 0).unwrap();
        assert_eq!(both.len(), 3);
        assert_eq!(both.longest(), 5);
        assert_eq!(both.tokens().lengths(), &[4, 2, 5]);
        assert_eq!(both.tokens().row_ids(2)[..5], [1, 5, 6, 7, 2]);
        assert_eq!(
            both.words(),
            &[vec![Some(1), None, Some(2)], vec![], vec![Some(3)]]
        );
        assert!(SpanBatch::concat(&[], 0).is_err());
    }

    #[test]
    fn labels_are_the_class_tokens_inside_the_length() {
        let b = SpanBatch::new(
            vec![
                (vec![1, 9, 5, 9, 6, 3, 2], vec![Some(5)]),
                (vec![1, 9, 2], vec![]),
            ],
            9,
        );
        let b = b.ok();
        assert_eq!(b.as_ref().map(|b| b.label_tokens(0, 9)), Some(vec![1, 3]));
        // Row 1 is padded with the class id: the padding is not a label.
        assert_eq!(b.map(|b| b.label_tokens(1, 9)), Some(vec![1]));
    }
}
