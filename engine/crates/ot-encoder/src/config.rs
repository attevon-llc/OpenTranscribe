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
    /// MPNet (`modeling_mpnet.py`): RoBERTa's positions (`padding_idx` 1), no token types, and
    /// a relative position bias added to every layer's scores ([`Relative::Buckets`]).
    Mpnet,
    /// DeBERTa-v2/v3 (`modeling_deberta_v2.py`) as GLiNER's backbone: word embeddings only
    /// (`position_biased_input = false`, no token types), the normalised rows zeroed at padding,
    /// and disentangled attention with shared keys ([`Relative::Disentangled`]).
    #[serde(rename = "deberta-v2")]
    DebertaV2,
}

impl Family {
    /// The family of a `config.json` `model_type`.
    #[must_use]
    pub(crate) fn from_model_type(model_type: &str) -> Option<Self> {
        match model_type {
            "bert" => Some(Self::Bert),
            "roberta" | "xlm-roberta" => Some(Self::Roberta),
            "distilbert" => Some(Self::Distilbert),
            "wav2vec2" => Some(Self::Wav2vec2),
            "mpnet" => Some(Self::Mpnet),
            "deberta-v2" => Some(Self::DebertaV2),
            _ => None,
        }
    }

    /// Whether the embedding layer adds a token type embedding (DistilBERT has none).
    #[must_use]
    pub fn has_token_types(self) -> bool {
        matches!(self, Self::Bert | Self::Roberta)
    }

    /// Whether the embedding layer adds an absolute position row (DeBERTa-v3 has none: its
    /// positions are relative, inside attention).
    #[must_use]
    pub(crate) fn has_position_table(self) -> bool {
        !matches!(self, Self::DebertaV2 | Self::Wav2vec2)
    }

    /// Whether a model's own attention is relative: the family has a [`Relative`] setting.
    #[must_use]
    pub(crate) fn is_relative(self) -> bool {
        matches!(self, Self::Mpnet | Self::DebertaV2)
    }

    /// Whether the model takes PCM rather than token ids.
    #[must_use]
    pub(crate) fn is_audio(self) -> bool {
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
    pub(crate) fn head_dim(&self) -> usize {
        self.hidden_size / self.num_heads.max(1)
    }

    /// The longest row the position table allows: every row for BERT and DistilBERT, two fewer
    /// for RoBERTa, whose first position is `pad_token_id + 1`; no limit for wav2vec2, whose
    /// limit is the manifest's `max_seq_length` in samples.
    #[must_use]
    pub(crate) fn max_tokens(&self, family: Family) -> usize {
        match family {
            Family::Roberta | Family::Mpnet => self
                .max_position_embeddings
                .saturating_sub(self.pad_token_id as usize + 1),
            // DeBERTa-v3 has no position table; `max_position_embeddings` is the length it was
            // trained on and the relative span's default.
            Family::Bert | Family::Distilbert | Family::DebertaV2 => self.max_position_embeddings,
            Family::Wav2vec2 => usize::MAX,
        }
    }

    /// Checks that every dimension is positive and the heads divide the width.
    ///
    /// # Errors
    ///
    /// A message naming the first inconsistency.
    pub(crate) fn validate(&self, family: Family) -> Result<(), String> {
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

/// A model's relative attention, as its `config.json` sets it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Relative {
    /// MPNet's T5-style bias: `key - query` bucketed (`relative_position_bucket`) and looked up
    /// per head in `rel.bias` (`[heads][buckets]`), added to the scaled scores. Positions are
    /// `0..seq`, padding included (`MPNetEncoder.compute_position_bias`).
    Buckets {
        /// Buckets (`relative_attention_num_buckets`; `compute_position_bias` uses 32).
        buckets: usize,
        /// Distance from which every pair shares the last bucket (`max_distance`, 128).
        max_distance: usize,
    },
    /// DeBERTa-v2's disentangled attention with shared keys and `pos_att_type = [p2c, c2p]`:
    /// the relative embeddings (`rel.emb`, `[2·span, d]`) layer-normalised (`norm_rel_ebd`)
    /// and projected by each layer's own query and key projections.
    Disentangled {
        /// `position_buckets` (0: no log bucketing).
        position_buckets: usize,
        /// `max_relative_positions` (`max_position_embeddings` when the config's is below 1).
        max_relative_positions: usize,
    },
}

impl Relative {
    /// MPNet's only setting (`compute_position_bias(num_buckets=32)`, `max_distance=128`).
    pub const MPNET: Self = Self::Buckets {
        buckets: 32,
        max_distance: 128,
    };

    /// The relative embedding rows of a disentangled model (`2 · span`), 0 for buckets.
    #[must_use]
    pub(crate) fn rel_rows(self) -> usize {
        match self {
            Self::Buckets { .. } => 0,
            Self::Disentangled {
                position_buckets,
                max_relative_positions,
            } => {
                2 * if position_buckets > 0 {
                    position_buckets
                } else {
                    max_relative_positions
                }
            }
        }
    }

    /// Checks the setting belongs to `family`.
    ///
    /// # Errors
    ///
    /// A message naming the mismatch.
    pub(crate) fn validate(relative: Option<Self>, family: Family) -> Result<(), String> {
        match (family, relative) {
            (Family::Mpnet, Some(Self::Buckets { buckets, .. })) if buckets > 0 => Ok(()),
            (
                Family::DebertaV2,
                Some(
                    r @ Self::Disentangled {
                        max_relative_positions,
                        ..
                    },
                ),
            ) if max_relative_positions > 0 && r.rel_rows() > 0 => Ok(()),
            (f, None) if !f.is_relative() => Ok(()),
            (f, r) => Err(format!("family {f:?} with relative attention {r:?}")),
        }
    }
}

/// Position ids of one right-padded row, as `transformers` computes them when none are passed.
///
/// BERT and DistilBERT: `0..seq` (`BertEmbeddings.position_ids`). RoBERTa/XLM-R: a running count
/// of non-pad ids starting at `pad + 1`, and `pad` itself at pad ids
/// (`create_position_ids_from_input_ids`, `modeling_xlm_roberta.py`).
#[must_use]
pub(crate) fn position_ids(family: Family, ids: &[u32], pad: u32) -> Vec<usize> {
    match family {
        Family::Bert | Family::Distilbert | Family::Wav2vec2 | Family::DebertaV2 => {
            (0..ids.len()).collect()
        }
        // MPNet's `create_position_ids_from_input_ids` with its fixed `padding_idx` of 1.
        Family::Roberta | Family::Mpnet => {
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
