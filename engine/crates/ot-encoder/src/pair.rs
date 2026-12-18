//! The input layout of a cross-encoder: one query and one passage in one row.
//!
//! `CrossEncoder.predict` tokenizes `(query, passage)` pairs (`cross_encoder/model.py`), and the
//! fast tokenizer's `TemplateProcessing` lays a pair out as
//!
//! - BERT: `[CLS] query [SEP] passage [SEP]`, token types 0 up to and including the first
//!   `[SEP]` and 1 after it (`BertTokenizerFast`, `bert-base-uncased`'s `tokenizer.json`);
//! - RoBERTa / XLM-R and MPNet: `<s> query </s></s> passage </s>`, one token type
//!   (`XLMRobertaTokenizerFast` and `MPNetTokenizerFast`, `build_inputs_with_special_tokens`);
//! - DeBERTa-v2: `[CLS] query [SEP] passage [SEP]` (`DebertaV2TokenizerFast`), and no token
//!   type table in the model GLiNER uses.
//!
//! The query comes first: the model was trained on that order, and swapping it changes the score.
//! Segments arrive already tokenized and truncated (tokenization and `longest_first` truncation
//! are `ot-engine-text`'s); this module only places them.

use crate::batch::TokenBatch;
use crate::config::Family;
use crate::error::EncoderError;

/// The special ids of a pair template.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PairTemplate {
    /// The family, which fixes the layout.
    pub family: Family,
    /// `[CLS]` / `<s>`.
    pub cls: u32,
    /// `[SEP]` / `</s>`.
    pub sep: u32,
    /// The padding id.
    pub pad: u32,
}

impl PairTemplate {
    /// One row's ids and token types for `(query, passage)`.
    #[must_use]
    pub(crate) fn row(&self, query: &[u32], passage: &[u32]) -> (Vec<u32>, Vec<u32>) {
        let (cls, sep) = (self.cls, self.sep);
        let mut ids = Vec::with_capacity(query.len() + passage.len() + 4);
        ids.push(cls);
        ids.extend_from_slice(query);
        ids.push(sep);
        if matches!(self.family, Family::Roberta | Family::Mpnet) {
            ids.push(sep);
        }
        let first = ids.len();
        ids.extend_from_slice(passage);
        ids.push(sep);
        let types = match self.family {
            Family::Bert => (0..ids.len()).map(|i| u32::from(i >= first)).collect(),
            // wav2vec2 takes no tokens; a template of it places ids with no token types.
            Family::Roberta
            | Family::Distilbert
            | Family::Mpnet
            | Family::DebertaV2
            | Family::Wav2vec2 => vec![0; ids.len()],
        };
        (ids, types)
    }

    /// A batch of pairs, right-padded; token types only for a family that has them.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] for an empty batch.
    pub fn batch(&self, pairs: &[(&[u32], &[u32])]) -> Result<TokenBatch, EncoderError> {
        let (ids, types): (Vec<_>, Vec<_>) = pairs.iter().map(|(q, p)| self.row(q, p)).unzip();
        let types = self.family.has_token_types().then_some(types);
        TokenBatch::from_rows(&ids, types.as_deref(), self.pad)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_bert_pair_puts_the_query_first_with_type_zero() {
        let t = PairTemplate {
            family: Family::Bert,
            cls: 101,
            sep: 102,
            pad: 0,
        };
        let (ids, types) = t.row(&[7, 8], &[9]);
        assert_eq!(ids, vec![101, 7, 8, 102, 9, 102]);
        assert_eq!(types, vec![0, 0, 0, 0, 1, 1]);
    }

    #[test]
    fn a_roberta_pair_has_a_double_separator_and_one_type() {
        let t = PairTemplate {
            family: Family::Roberta,
            cls: 0,
            sep: 2,
            pad: 1,
        };
        let (ids, types) = t.row(&[7], &[9, 10]);
        assert_eq!(ids, vec![0, 7, 2, 2, 9, 10, 2]);
        assert!(types.iter().all(|&t| t == 0));
        let batch = t.batch(&[(&[7], &[9, 10]), (&[5], &[])]).unwrap();
        assert_eq!(batch.lengths(), &[7, 5]);
        assert_eq!(batch.row_ids(1), &[0, 5, 2, 2, 2, 1, 1]);
        assert!(
            batch
                .row_types(0)
                .is_some_and(|t| t.iter().all(|&v| v == 0))
        );
    }
}
