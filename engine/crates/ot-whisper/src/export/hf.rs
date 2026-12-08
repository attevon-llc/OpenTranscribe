//! A Hugging Face Whisper snapshot: its three JSON files (the weights are read by
//! [`super::snapshot::HfWeights`]).
//!
//! Field references: `WhisperConfig` and `GenerationConfig` in the `transformers` 5.10.4 docs
//! (<https://huggingface.co/docs/transformers/v5.10.4/en/model_doc/whisper>).

use std::collections::{BTreeMap, HashMap};
use std::path::Path;

use serde::Deserialize;

use super::ExportError;
use super::snapshot::read_json;
use crate::manifest::{Dims, TokenIds};

/// `config.json`, the fields the runtime needs.
#[derive(Debug, Deserialize)]
pub(super) struct HfConfig {
    #[serde(default)]
    model_type: String,
    num_mel_bins: usize,
    max_source_positions: usize,
    max_target_positions: usize,
    d_model: usize,
    encoder_layers: usize,
    decoder_layers: usize,
    encoder_attention_heads: usize,
    decoder_attention_heads: usize,
    encoder_ffn_dim: usize,
    decoder_ffn_dim: usize,
    vocab_size: usize,
    #[serde(default = "yes")]
    tie_word_embeddings: bool,
    #[serde(default)]
    scale_embedding: bool,
    #[serde(default = "gelu")]
    activation_function: String,
}

fn yes() -> bool {
    true
}

fn gelu() -> String {
    "gelu".into()
}

impl HfConfig {
    pub(super) fn dims(&self) -> Result<Dims, ExportError> {
        if self.model_type != "whisper" {
            return Err(ExportError::Unsupported(format!(
                "model_type is `{}`, not `whisper`",
                self.model_type
            )));
        }
        if !self.tie_word_embeddings {
            return Err(ExportError::Unsupported(
                "untied output projection (Whisper ties it to the token embedding)".into(),
            ));
        }
        if self.scale_embedding {
            return Err(ExportError::Unsupported("scale_embedding = true".into()));
        }
        if self.activation_function != "gelu" {
            return Err(ExportError::Unsupported(format!(
                "activation `{}` (only exact-erf `gelu`)",
                self.activation_function
            )));
        }
        Ok(Dims {
            num_mel_bins: self.num_mel_bins,
            max_source_positions: self.max_source_positions,
            max_target_positions: self.max_target_positions,
            d_model: self.d_model,
            encoder_layers: self.encoder_layers,
            decoder_layers: self.decoder_layers,
            encoder_attention_heads: self.encoder_attention_heads,
            decoder_attention_heads: self.decoder_attention_heads,
            encoder_ffn_dim: self.encoder_ffn_dim,
            decoder_ffn_dim: self.decoder_ffn_dim,
            vocab_size: self.vocab_size,
        })
    }
}

/// `generation_config.json`, the fields the runtime needs.
#[derive(Debug, Deserialize)]
pub(super) struct HfGeneration {
    #[serde(default)]
    pub(super) alignment_heads: Vec<[usize; 2]>,
    #[serde(default)]
    pub(super) suppress_tokens: Vec<u32>,
    #[serde(default)]
    pub(super) begin_suppress_tokens: Vec<u32>,
    #[serde(default)]
    pub(super) lang_to_id: BTreeMap<String, u32>,
    #[serde(default)]
    task_to_id: BTreeMap<String, u32>,
    no_timestamps_token_id: u32,
    decoder_start_token_id: u32,
    eos_token_id: u32,
    prev_sot_token_id: Option<u32>,
}

#[derive(Debug, Deserialize)]
struct HfTokenizer {
    #[serde(default)]
    added_tokens: Vec<AddedToken>,
}

#[derive(Debug, Deserialize)]
struct AddedToken {
    id: u32,
    content: String,
}

/// The cross-attention heads word timing reads: `generation_config.json`'s `alignment_heads` when
/// it lists some and every one is a head of this decoder, else every head of the decoder's second
/// half (layers `decoder_layers / 2` up). The fallback is what CTranslate2's Whisper converter
/// (`ctranslate2/converters/transformers.py`, `WhisperLoader.set_config`) gives a checkpoint
/// outside OpenAI's own table, so a distilled build times its words on the heads faster-whisper
/// 1.2.1's build of it uses: distil-medium.en and distil-large-v2 list none, and distil-small.en
/// lists its teacher's (layers up to 11 of a 4-layer decoder).
pub(super) fn alignment_heads(generation: &HfGeneration, dims: &Dims) -> Vec<[usize; 2]> {
    let (layers, heads) = (dims.decoder_layers, dims.decoder_attention_heads);
    let listed = &generation.alignment_heads;
    if !listed.is_empty() && listed.iter().all(|[l, h]| *l < layers && *h < heads) {
        return listed.clone();
    }
    (layers / 2..layers)
        .flat_map(|l| (0..heads).map(move |h| [l, h]))
        .collect()
}

/// Language codes without the token brackets: `<|en|>` to `en`.
pub(super) fn languages(generation: &HfGeneration) -> BTreeMap<String, u32> {
    generation
        .lang_to_id
        .iter()
        .map(|(token, id)| {
            let code = token.trim_start_matches("<|").trim_end_matches("|>");
            (code.to_string(), *id)
        })
        .collect()
}

/// The special ids, from `generation_config.json` first and the tokenizer's added tokens for the
/// ids it does not carry.
pub(super) fn token_ids(dir: &Path, generation: &HfGeneration) -> Result<TokenIds, ExportError> {
    let tokenizer: HfTokenizer = read_json(&dir.join("tokenizer.json"))?;
    let added: HashMap<&str, u32> = tokenizer
        .added_tokens
        .iter()
        .map(|t| (t.content.as_str(), t.id))
        .collect();
    let find = |names: &[&str]| -> Result<u32, ExportError> {
        names
            .iter()
            .find_map(|n| added.get(n).copied())
            .ok_or_else(|| ExportError::Invalid(format!("tokenizer.json has none of {names:?}")))
    };
    let task = |name: &str, token: &str| -> Result<u32, ExportError> {
        match generation.task_to_id.get(name) {
            Some(id) => Ok(*id),
            None => find(&[token]),
        }
    };
    Ok(TokenIds {
        eot: generation.eos_token_id,
        sot: generation.decoder_start_token_id,
        sot_prev: match generation.prev_sot_token_id {
            Some(id) => id,
            None => find(&["<|startofprev|>"])?,
        },
        sot_lm: find(&["<|startoflm|>"])?,
        no_speech: find(&["<|nospeech|>", "<|nocaptions|>"])?,
        no_timestamps: generation.no_timestamps_token_id,
        transcribe: task("transcribe", "<|transcribe|>")?,
        translate: task("translate", "<|translate|>")?,
    })
}
