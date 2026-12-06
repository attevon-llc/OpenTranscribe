//! Model families and their dimensions, as the Hugging Face `config.json` states them.
//!
//! Field references: `BertConfig`, `XLMRobertaConfig` / `RobertaConfig` and `DistilBertConfig`
//! in the `transformers` 5.10.4 docs
//! (<https://huggingface.co/docs/transformers/v5.10.4/en/model_doc/bert#transformers.BertConfig>).
//! The three text families share one block (post-LN self-attention and MLP); they differ only in
//! the embedding layer and the classifier head, so one host reference and one device path run
//! them. wav2vec2 (`Wav2Vec2Config`) runs the same post-LN block after an audio front end
//! ([`crate::audio::AudioDims`]) instead of an embedding layer.

use serde::{Deserialize, Serialize};

/// The encoder families this runtime runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Family {
    /// BERT: word + token type + absolute position embeddings, positions `0..len`.
    Bert,
    /// RoBERTa and XLM-R: positions start at `pad_token_id + 1` and are counted over non-pad
    /// ids (`create_position_ids_from_input_ids`, `modeling_xlm_roberta.py`); one token type.
    Roberta,
    /// DistilBERT: word + position embeddings, no token types, layer norm epsilon fixed at 1e-12.
    Distilbert,
    /// wav2vec2 with the post-LN encoder (`do_stable_layer_norm = false`): PCM in, no
    /// vocabulary, no position table (positions come from a convolution).
    Wav2vec2,
}

impl Family {
    /// The family of a `config.json` `model_type`.
    #[must_use]
    pub fn from_model_type(model_type: &str) -> Option<Self> {
        match model_type {
            "bert" => Some(Self::Bert),
            "roberta" | "xlm-roberta" => Some(Self::Roberta),
            "distilbert" => Some(Self::Distilbert),
            "wav2vec2" => Some(Self::Wav2vec2),
            _ => None,
        }
    }

    /// Whether the embedding layer adds a token type embedding (DistilBERT has none).
    #[must_use]
    pub fn has_token_types(self) -> bool {
        matches!(self, Self::Bert | Self::Roberta)
    }

    /// Whether the model takes PCM rather than token ids.
    #[must_use]
    pub fn is_audio(self) -> bool {
        self == Self::Wav2vec2
    }
}

/// The dimensions of one model, in the names this crate uses for every family.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Dims {
    /// Model width `d` (`hidden_size`, DistilBERT `dim`).
    pub hidden_size: usize,
    /// Encoder layers (`num_hidden_layers`, DistilBERT `n_layers`).
    pub num_layers: usize,
    /// Attention heads (`num_attention_heads`, DistilBERT `n_heads`).
    pub num_heads: usize,
    /// MLP width (`intermediate_size`, DistilBERT `hidden_dim`).
    pub intermediate_size: usize,
    /// Vocabulary rows.
    pub vocab_size: usize,
    /// Position embedding rows.
    pub max_position_embeddings: usize,
    /// Token type rows; 0 for DistilBERT.
    pub type_vocab_size: usize,
    /// Layer norm epsilon of every norm in the model.
    pub layer_norm_eps: f64,
    /// The padding id (RoBERTa's positions depend on it).
    pub pad_token_id: u32,
}

impl Dims {
    /// Width of one attention head.
    #[must_use]
    pub fn head_dim(&self) -> usize {
        self.hidden_size / self.num_heads.max(1)
    }

    /// The longest row the position table allows: every row for BERT and DistilBERT, two fewer
    /// for RoBERTa, whose first position is `pad_token_id + 1`; no limit for wav2vec2, whose
    /// limit is the manifest's `max_seq_length` in samples.
    #[must_use]
    pub fn max_tokens(&self, family: Family) -> usize {
        match family {
            Family::Roberta => self
                .max_position_embeddings
                .saturating_sub(self.pad_token_id as usize + 1),
            Family::Bert | Family::Distilbert => self.max_position_embeddings,
            Family::Wav2vec2 => usize::MAX,
        }
    }

    /// Checks that every dimension is positive and the heads divide the width.
    ///
    /// # Errors
    ///
    /// A message naming the first inconsistency.
    pub fn validate(&self, family: Family) -> Result<(), String> {
        let positive = [
            self.hidden_size,
            self.num_layers,
            self.num_heads,
            self.intermediate_size,
        ];
        if positive.contains(&0) {
            return Err("a dimension is zero".into());
        }
        if !self.hidden_size.is_multiple_of(self.num_heads) {
            return Err("hidden_size is not a multiple of the head count".into());
        }
        if !(self.layer_norm_eps > 0.0 && self.layer_norm_eps < 1e-2) {
            return Err(format!(
                "layer_norm_eps {} is implausible",
                self.layer_norm_eps
            ));
        }
        if family.is_audio() {
            return match (
                self.vocab_size,
                self.max_position_embeddings,
                self.type_vocab_size,
            ) {
                (0, 0, 0) => Ok(()),
                _ => Err("an audio model has no vocabulary, position or type table".into()),
            };
        }
        if self.vocab_size == 0 || self.max_position_embeddings == 0 {
            return Err("a dimension is zero".into());
        }
        if family.has_token_types() != (self.type_vocab_size > 0) {
            return Err(format!(
                "type_vocab_size {} does not fit family {family:?}",
                self.type_vocab_size
            ));
        }
        if (self.pad_token_id as usize) >= self.vocab_size {
            return Err("pad_token_id is outside the vocabulary".into());
        }
        if self.max_tokens(family) == 0 {
            return Err("the position table leaves no room for a token".into());
        }
        Ok(())
    }
}

/// Position ids of one right-padded row, as `transformers` computes them when none are passed.
///
/// BERT and DistilBERT: `0..seq` (`BertEmbeddings.position_ids`). RoBERTa/XLM-R: a running count
/// of non-pad ids starting at `pad + 1`, and `pad` itself at pad ids
/// (`create_position_ids_from_input_ids`, `modeling_xlm_roberta.py`).
#[must_use]
pub fn position_ids(family: Family, ids: &[u32], pad: u32) -> Vec<usize> {
    match family {
        Family::Bert | Family::Distilbert | Family::Wav2vec2 => (0..ids.len()).collect(),
        Family::Roberta => {
            let pad = pad as usize;
            let mut seen = 0usize;
            ids.iter()
                .map(|&id| {
                    if id as usize == pad {
                        pad
                    } else {
                        seen += 1;
                        seen + pad
                    }
                })
                .collect()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roberta_positions_start_after_the_pad_id_and_pads_keep_it() {
        assert_eq!(
            position_ids(Family::Roberta, &[0, 7, 9, 1, 1], 1),
            vec![2, 3, 4, 1, 1]
        );
        assert_eq!(position_ids(Family::Bert, &[101, 7, 0], 0), vec![0, 1, 2]);
    }

    #[test]
    fn roberta_loses_the_offset_rows_of_the_position_table() {
        let dims = Dims {
            hidden_size: 8,
            num_layers: 1,
            num_heads: 2,
            intermediate_size: 16,
            vocab_size: 10,
            max_position_embeddings: 514,
            type_vocab_size: 1,
            layer_norm_eps: 1e-5,
            pad_token_id: 1,
        };
        assert_eq!(dims.max_tokens(Family::Roberta), 512);
        assert_eq!(dims.validate(Family::Roberta), Ok(()));
        assert!(dims.validate(Family::Distilbert).is_err());
    }
}
