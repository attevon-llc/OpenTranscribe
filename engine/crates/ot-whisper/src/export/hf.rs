//! A Hugging Face Whisper snapshot: its three JSON files and its safetensors weights.
//!
//! Field references: `WhisperConfig` and `GenerationConfig` in the `transformers` 5.10.4 docs
//! (<https://huggingface.co/docs/transformers/v5.10.4/en/model_doc/whisper>), and the
//! `model.safetensors.index.json` weight map the Hub writes for sharded checkpoints.

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};

use serde::Deserialize;

use super::ExportError;
use crate::manifest::{Dims, TokenIds};
use crate::st::MappedSafetensors;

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

/// The snapshot's weights: one file, or the shards of `model.safetensors.index.json`.
pub(super) struct HfWeights {
    files: Vec<MappedSafetensors>,
    owner: HashMap<String, usize>,
    prefix: &'static str,
}

#[derive(Debug, Deserialize)]
struct WeightIndex {
    weight_map: BTreeMap<String, String>,
}

impl HfWeights {
    pub(super) fn open(dir: &Path) -> Result<Self, ExportError> {
        let index_path = dir.join("model.safetensors.index.json");
        let (paths, owner_names): (Vec<PathBuf>, Vec<(String, String)>) = if index_path.is_file() {
            let index: WeightIndex = read_json(&index_path)?;
            let mut shards: Vec<String> = index.weight_map.values().cloned().collect();
            shards.sort();
            shards.dedup();
            (
                shards.iter().map(|s| dir.join(s)).collect(),
                index.weight_map.into_iter().collect(),
            )
        } else {
            (vec![dir.join("model.safetensors")], Vec::new())
        };
        let files = paths
            .iter()
            .map(|p| MappedSafetensors::open(p))
            .collect::<Result<Vec<_>, _>>()?;
        let mut owner = HashMap::new();
        if owner_names.is_empty() {
            for name in files[0].tensors()?.names() {
                owner.insert(name.to_string(), 0);
            }
        } else {
            for (name, shard) in owner_names {
                let at = paths.iter().position(|p| p.ends_with(&shard)).unwrap_or(0);
                owner.insert(name, at);
            }
        }
        let prefix = if owner.contains_key("model.encoder.conv1.weight") {
            "model."
        } else {
            ""
        };
        Ok(Self {
            files,
            owner,
            prefix,
        })
    }

    /// A tensor by its name under `model.` (or the bare name in a `WhisperModel` checkpoint).
    pub(super) fn f32(&self, name: &str) -> Result<(Vec<usize>, Vec<f32>), ExportError> {
        let full = format!("{}{name}", self.prefix);
        let file = self
            .owner
            .get(&full)
            .and_then(|i| self.files.get(*i))
            .ok_or_else(|| ExportError::Invalid(format!("checkpoint has no tensor `{full}`")))?;
        Ok(file.f32(&full)?)
    }
}

pub(super) fn read_json<T: for<'de> Deserialize<'de>>(path: &Path) -> Result<T, ExportError> {
    let text = std::fs::read_to_string(path).map_err(|source| ExportError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    serde_json::from_str(&text).map_err(|source| ExportError::Json {
        path: path.to_path_buf(),
        source,
    })
}

/// `(repository, revision)` from a Hub cache path `.../models--org--name/snapshots/<revision>`.
#[must_use]
pub fn snapshot_source(dir: &Path) -> Option<(String, String)> {
    let revision = dir.file_name()?.to_str()?.to_string();
    let snapshots = dir.parent()?;
    if snapshots.file_name()? != "snapshots" {
        return None;
    }
    let repo_dir = snapshots.parent()?.file_name()?.to_str()?;
    let repository = repo_dir.strip_prefix("models--")?.replacen("--", "/", 1);
    Some((repository, revision))
}
