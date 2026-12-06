//! The input of every backend: right-padded token ids with a valid length per row.
//!
//! Lengths, not a mask, because the device kernels take a length per row (`nattn_flash_lens_*`,
//! plan section 3.2) and every tokenizer the app uses pads on the right, where a length and
//! `transformers`' attention mask say the same thing. Ids past a row's length are padding: the
//! reference reads them only where `transformers` does (RoBERTa's position ids), and no valid
//! position attends to them.

use crate::config::Family;
use crate::error::EncoderError;
use crate::manifest::Manifest;

/// A batch of `rows` rows of `seq` tokens each, right-padded.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TokenBatch {
    seq: usize,
    ids: Vec<u32>,
    type_ids: Option<Vec<u32>>,
    lengths: Vec<usize>,
}

impl TokenBatch {
    /// Pads unpadded rows to the longest with `pad`, recording each row's length. Token types,
    /// when given, are padded with 0.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] for an empty batch, an empty row, or token types whose rows
    /// differ in length from the ids'.
    pub fn from_rows(
        rows: &[Vec<u32>],
        type_rows: Option<&[Vec<u32>]>,
        pad: u32,
    ) -> Result<Self, EncoderError> {
        let seq = rows.iter().map(Vec::len).max().unwrap_or(0);
        let lengths: Vec<usize> = rows.iter().map(Vec::len).collect();
        let mut ids = Vec::with_capacity(rows.len() * seq);
        for row in rows {
            ids.extend_from_slice(row);
            ids.resize(ids.len() + seq - row.len(), pad);
        }
        let type_ids = match type_rows {
            None => None,
            Some(types) => {
                if types.len() != rows.len()
                    || types.iter().zip(rows).any(|(t, r)| t.len() != r.len())
                {
                    return Err(EncoderError::Shape(
                        "token type rows differ in length from the id rows".into(),
                    ));
                }
                let mut out = Vec::with_capacity(rows.len() * seq);
                for row in types {
                    out.extend_from_slice(row);
                    out.resize(out.len() + seq - row.len(), 0);
                }
                Some(out)
            }
        };
        Self::padded(seq, ids, type_ids, lengths)
    }

    /// A batch already padded to `seq`: `ids` (and `type_ids`) hold `lengths.len() * seq` values.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] when the buffers disagree with the row count and `seq`, or a
    /// length is zero or longer than `seq`.
    pub fn padded(
        seq: usize,
        ids: Vec<u32>,
        type_ids: Option<Vec<u32>>,
        lengths: Vec<usize>,
    ) -> Result<Self, EncoderError> {
        let rows = lengths.len();
        if rows == 0 || seq == 0 {
            return Err(EncoderError::Shape("an empty batch".into()));
        }
        if ids.len() != rows * seq || type_ids.as_ref().is_some_and(|t| t.len() != rows * seq) {
            return Err(EncoderError::Shape(format!(
                "{rows} rows of {seq} need {} ids",
                rows * seq
            )));
        }
        if let Some(bad) = lengths.iter().find(|&&n| n == 0 || n > seq) {
            return Err(EncoderError::Shape(format!(
                "a row length of {bad} is outside 1..={seq}"
            )));
        }
        Ok(Self {
            seq,
            ids,
            type_ids,
            lengths,
        })
    }

    /// Rows in the batch.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.lengths.len()
    }

    /// Padded length of every row.
    #[must_use]
    pub fn seq(&self) -> usize {
        self.seq
    }

    /// Valid tokens of each row.
    #[must_use]
    pub fn lengths(&self) -> &[usize] {
        &self.lengths
    }

    /// The ids of row `r`, padding included.
    #[must_use]
    pub fn row_ids(&self, r: usize) -> &[u32] {
        self.ids
            .get(r * self.seq..(r + 1) * self.seq)
            .unwrap_or(&[])
    }

    /// The token types of row `r`, padding included, when the batch has them.
    #[must_use]
    pub fn row_types(&self, r: usize) -> Option<&[u32]> {
        self.type_ids
            .as_ref()
            .and_then(|t| t.get(r * self.seq..(r + 1) * self.seq))
    }

    /// Checks the batch against a model: ids in the vocabulary, token types only where the
    /// family has them and inside the table, no row longer than `max_seq_length`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Token`], [`EncoderError::TokenType`] or [`EncoderError::TooLong`].
    pub fn check(&self, manifest: &Manifest) -> Result<(), EncoderError> {
        let dims = &manifest.dims;
        if let Some(&len) = self
            .lengths
            .iter()
            .max()
            .filter(|&&n| n > manifest.max_seq_length)
        {
            return Err(EncoderError::TooLong {
                len,
                max: manifest.max_seq_length,
            });
        }
        if self.seq > dims.max_tokens(manifest.family) {
            return Err(EncoderError::TooLong {
                len: self.seq,
                max: dims.max_tokens(manifest.family),
            });
        }
        for r in 0..self.rows() {
            if let Some(&id) = self
                .row_ids(r)
                .iter()
                .find(|&&id| id as usize >= dims.vocab_size)
            {
                return Err(EncoderError::Token {
                    row: r,
                    id,
                    vocab: dims.vocab_size,
                });
            }
        }
        match (&self.type_ids, manifest.family) {
            (Some(_), Family::Distilbert) => Err(EncoderError::TokenType(
                "DistilBERT has no token types".into(),
            )),
            (Some(t), _) if t.iter().any(|&v| v as usize >= dims.type_vocab_size) => {
                Err(EncoderError::TokenType(format!(
                    "a type id is outside the table of {}",
                    dims.type_vocab_size
                )))
            }
            _ => Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rows_are_right_padded_with_their_lengths_kept() {
        let batch = TokenBatch::from_rows(&[vec![5, 6, 7], vec![8]], None, 1).unwrap();
        assert_eq!(batch.seq(), 3);
        assert_eq!(batch.lengths(), &[3, 1]);
        assert_eq!(batch.row_ids(1), &[8, 1, 1]);
    }

    #[test]
    fn a_zero_length_row_is_refused() {
        assert!(TokenBatch::padded(2, vec![1, 2, 3, 4], None, vec![2, 0]).is_err());
        assert!(TokenBatch::padded(2, vec![1, 2, 3], None, vec![2, 1]).is_err());
    }
}
