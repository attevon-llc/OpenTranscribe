//! A Hugging Face BERT-family snapshot: `config.json`, the safetensors weights, and for a
//! sentence-transformers model `modules.json` with its module folders.
//!
//! Field references: the `transformers` 5.10.4 configuration classes (`BertConfig`,
//! `XLMRobertaConfig`, `DistilBertConfig`), the `model.safetensors.index.json` weight map the Hub
//! writes for sharded checkpoints, and sentence-transformers 5.7.0's module files
//! (`modules.json`; `Pooling`'s `config.json` in both the current `pooling_mode` form and the
//! legacy `pooling_mode_*_tokens` booleans; `Dense`'s `config.json` and `model.safetensors`).

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};

use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;

use super::ExportError;
use crate::config::{Dims, Family};
use crate::head::{Activation, DenseActivation, DenseLayer, Head, PoolerActivation, Pooling};

/// `config.json`, the fields the runtime reads, under both naming schemes.
#[derive(Debug, Deserialize)]
pub(super) struct HfConfig {
    #[serde(default)]
    model_type: String,
    #[serde(default)]
    architectures: Vec<String>,
    hidden_size: Option<usize>,
    dim: Option<usize>,
    num_hidden_layers: Option<usize>,
    n_layers: Option<usize>,
    num_attention_heads: Option<usize>,
    n_heads: Option<usize>,
    intermediate_size: Option<usize>,
    hidden_dim: Option<usize>,
    vocab_size: usize,
    max_position_embeddings: usize,
    type_vocab_size: Option<usize>,
    layer_norm_eps: Option<f64>,
    pad_token_id: Option<u32>,
    hidden_act: Option<String>,
    activation: Option<String>,
    position_embedding_type: Option<String>,
    #[serde(default)]
    id2label: BTreeMap<String, String>,
    problem_type: Option<String>,
    sbert_ce_default_activation_function: Option<String>,
    sentence_transformers: Option<HashMap<String, serde_json::Value>>,
}

fn need(value: Option<usize>, name: &str) -> Result<usize, ExportError> {
    value.ok_or_else(|| ExportError::Invalid(format!("config.json has no `{name}`")))
}

impl HfConfig {
    pub(super) fn family(&self) -> Result<Family, ExportError> {
        Family::from_model_type(&self.model_type).ok_or_else(|| {
            ExportError::Unsupported(format!(
                "model_type `{}` (bert, roberta, xlm-roberta, distilbert)",
                self.model_type
            ))
        })
    }

    pub(super) fn dims(&self, family: Family) -> Result<Dims, ExportError> {
        let act = match family {
            Family::Distilbert => self.activation.as_deref(),
            Family::Bert | Family::Roberta => self.hidden_act.as_deref(),
        };
        if act != Some("gelu") {
            return Err(ExportError::Unsupported(format!(
                "activation {act:?} (only exact-erf `gelu`)"
            )));
        }
        if let Some(kind) = self
            .position_embedding_type
            .as_deref()
            .filter(|k| *k != "absolute")
        {
            return Err(ExportError::Unsupported(format!(
                "position_embedding_type `{kind}` (only absolute)"
            )));
        }
        let dims = if family == Family::Distilbert {
            Dims {
                hidden_size: need(self.dim, "dim")?,
                num_layers: need(self.n_layers, "n_layers")?,
                num_heads: need(self.n_heads, "n_heads")?,
                intermediate_size: need(self.hidden_dim, "hidden_dim")?,
                vocab_size: self.vocab_size,
                max_position_embeddings: self.max_position_embeddings,
                type_vocab_size: 0,
                // Hard-coded in `modeling_distilbert.py` (`nn.LayerNorm(config.dim, eps=1e-12)`).
                layer_norm_eps: 1e-12,
                pad_token_id: self.pad_token_id.unwrap_or(0),
            }
        } else {
            Dims {
                hidden_size: need(self.hidden_size, "hidden_size")?,
                num_layers: need(self.num_hidden_layers, "num_hidden_layers")?,
                num_heads: need(self.num_attention_heads, "num_attention_heads")?,
                intermediate_size: need(self.intermediate_size, "intermediate_size")?,
                vocab_size: self.vocab_size,
                max_position_embeddings: self.max_position_embeddings,
                type_vocab_size: need(self.type_vocab_size, "type_vocab_size")?,
                layer_norm_eps: self.layer_norm_eps.unwrap_or(1e-12),
                pad_token_id: self.pad_token_id.unwrap_or(0),
            }
        };
        dims.validate(family).map_err(ExportError::Invalid)?;
        Ok(dims)
    }

    /// The classifier head of a `*ForSequenceClassification` checkpoint.
    pub(super) fn classifier(&self, family: Family) -> Result<Head, ExportError> {
        if !self
            .architectures
            .iter()
            .any(|a| a.ends_with("ForSequenceClassification"))
        {
            return Err(ExportError::Unsupported(format!(
                "architectures {:?} without modules.json: neither a sequence classifier nor a sentence-transformers model",
                self.architectures
            )));
        }
        let mut ids: Vec<(usize, &String)> = self
            .id2label
            .iter()
            .map(|(k, v)| {
                k.parse::<usize>()
                    .map(|i| (i, v))
                    .map_err(|_| ExportError::Invalid(format!("id2label key `{k}`")))
            })
            .collect::<Result<_, _>>()?;
        ids.sort();
        if ids.iter().enumerate().any(|(i, (k, _))| i != *k) || ids.is_empty() {
            return Err(ExportError::Invalid("id2label is not 0..num_labels".into()));
        }
        let labels: Vec<String> = ids.into_iter().map(|(_, v)| v.clone()).collect();
        Ok(Head::Classify {
            pooler: match family {
                Family::Distilbert => PoolerActivation::Relu,
                Family::Bert | Family::Roberta => PoolerActivation::Tanh,
            },
            activation: self.activation_fn(labels.len())?,
            labels,
        })
    }

    /// `CrossEncoder.get_default_activation_fn` when the config names a cross-encoder
    /// activation, else the `text-classification` pipeline's default `function_to_apply`.
    fn activation_fn(&self, num_labels: usize) -> Result<Activation, ExportError> {
        let cross_encoder = self
            .sentence_transformers
            .as_ref()
            .and_then(|m| m.get("activation_fn"))
            .and_then(serde_json::Value::as_str)
            .or(self.sbert_ce_default_activation_function.as_deref());
        if let Some(path) = cross_encoder {
            return match path {
                "torch.nn.modules.linear.Identity" => Ok(Activation::Identity),
                "torch.nn.modules.activation.Sigmoid" => Ok(Activation::Sigmoid),
                other => Err(ExportError::Unsupported(format!(
                    "cross-encoder activation `{other}`"
                ))),
            };
        }
        Ok(match self.problem_type.as_deref() {
            Some("regression") => Activation::Identity,
            Some("multi_label_classification") => Activation::Sigmoid,
            _ if num_labels == 1 => Activation::Sigmoid,
            _ => Activation::Softmax,
        })
    }
}

/// One entry of `modules.json`.
#[derive(Debug, Deserialize)]
struct ModuleEntry {
    path: String,
    #[serde(rename = "type")]
    kind: String,
}

impl ModuleEntry {
    /// The class name: the last dotted component of `type`, so the legacy
    /// `sentence_transformers.models.Pooling` and the current
    /// `sentence_transformers.sentence_transformer.modules.pooling.Pooling` are one module.
    fn class(&self) -> &str {
        self.kind.rsplit('.').next().unwrap_or(&self.kind)
    }
}

/// `1_Pooling/config.json` in either form.
#[derive(Debug, Deserialize)]
struct PoolingConfig {
    pooling_mode: Option<String>,
    #[serde(default)]
    pooling_mode_cls_token: bool,
    #[serde(default)]
    pooling_mode_mean_tokens: bool,
    #[serde(default)]
    pooling_mode_max_tokens: bool,
    #[serde(default)]
    pooling_mode_mean_sqrt_len_tokens: bool,
    #[serde(default)]
    pooling_mode_weightedmean_tokens: bool,
    #[serde(default)]
    pooling_mode_lasttoken: bool,
}

impl PoolingConfig {
    fn mode(&self) -> Result<Pooling, ExportError> {
        if let Some(mode) = &self.pooling_mode {
            return match mode.as_str() {
                "mean" => Ok(Pooling::Mean),
                "cls" => Ok(Pooling::Cls),
                "max" => Ok(Pooling::Max),
                other => Err(ExportError::Unsupported(format!("pooling mode `{other}`"))),
            };
        }
        let flags = [
            (self.pooling_mode_cls_token, Some(Pooling::Cls)),
            (self.pooling_mode_mean_tokens, Some(Pooling::Mean)),
            (self.pooling_mode_max_tokens, Some(Pooling::Max)),
            (self.pooling_mode_mean_sqrt_len_tokens, None),
            (self.pooling_mode_weightedmean_tokens, None),
            (self.pooling_mode_lasttoken, None),
        ];
        let set: Vec<Option<Pooling>> = flags.iter().filter(|(on, _)| *on).map(|f| f.1).collect();
        match set.as_slice() {
            [Some(mode)] => Ok(*mode),
            _ => Err(ExportError::Unsupported(
                "pooling: exactly one of cls, mean, max must be set".into(),
            )),
        }
    }
}

/// `2_Dense/config.json`.
#[derive(Debug, Deserialize)]
struct DenseConfig {
    in_features: usize,
    out_features: usize,
    #[serde(default = "yes")]
    bias: bool,
    activation_function: Option<String>,
}

fn yes() -> bool {
    true
}

/// A sentence-transformers model's head, and the folders of its `Dense` layers in order.
pub(super) struct StHead {
    pub(super) head: Head,
    pub(super) dense_dirs: Vec<PathBuf>,
}

/// Reads `modules.json` when the snapshot has one: Transformer at the root, Pooling, any Dense
/// layers, an optional Normalize last.
pub(super) fn sentence_transformers_head(dir: &Path) -> Result<Option<StHead>, ExportError> {
    let path = dir.join("modules.json");
    if !path.is_file() {
        return Ok(None);
    }
    let modules: Vec<ModuleEntry> = read_json(&path)?;
    let classes: Vec<&str> = modules.iter().map(ModuleEntry::class).collect();
    let (Some(transformer), Some(pooling)) = (modules.first(), modules.get(1)) else {
        return Err(ExportError::Unsupported(format!("modules {classes:?}")));
    };
    if transformer.class() != "Transformer" || !transformer.path.is_empty() {
        return Err(ExportError::Unsupported(format!(
            "modules {classes:?}: the Transformer must be first and at the snapshot root"
        )));
    }
    if pooling.class() != "Pooling" {
        return Err(ExportError::Unsupported(format!(
            "modules {classes:?}: Pooling must follow the Transformer"
        )));
    }
    let pooling: PoolingConfig = read_json(&dir.join(&pooling.path).join("config.json"))?;
    let mut dense = Vec::new();
    let mut dense_dirs = Vec::new();
    let mut normalize = false;
    for module in &modules[2..] {
        match module.class() {
            "Dense" if !normalize => {
                let module_dir = dir.join(&module.path);
                let cfg: DenseConfig = read_json(&module_dir.join("config.json"))?;
                let activation = match cfg.activation_function.as_deref() {
                    None | Some("torch.nn.modules.activation.Tanh") => DenseActivation::Tanh,
                    Some("torch.nn.modules.linear.Identity") => DenseActivation::Identity,
                    Some(other) => {
                        return Err(ExportError::Unsupported(format!(
                            "Dense activation `{other}`"
                        )));
                    }
                };
                dense.push(DenseLayer {
                    in_features: cfg.in_features,
                    out_features: cfg.out_features,
                    bias: cfg.bias,
                    activation,
                });
                dense_dirs.push(module_dir);
            }
            "Normalize" if !normalize => normalize = true,
            _ => {
                return Err(ExportError::Unsupported(format!(
                    "modules {classes:?}: only Dense layers and a final Normalize may follow Pooling"
                )));
            }
        }
    }
    Ok(Some(StHead {
        head: Head::Embed {
            pooling: pooling.mode()?,
            dense,
            normalize,
        },
        dense_dirs,
    }))
}

/// `sentence_bert_config.json`'s `max_seq_length`, when the snapshot has one.
pub(super) fn st_max_seq_length(dir: &Path) -> Result<Option<usize>, ExportError> {
    #[derive(Deserialize)]
    struct SbertConfig {
        max_seq_length: Option<usize>,
    }
    let path = dir.join("sentence_bert_config.json");
    if !path.is_file() {
        return Ok(None);
    }
    let cfg: SbertConfig = read_json(&path)?;
    Ok(cfg.max_seq_length)
}

/// A snapshot's weights: one file, or the shards of `model.safetensors.index.json`.
pub(super) struct HfWeights {
    files: Vec<MappedSafetensors>,
    owner: HashMap<String, usize>,
    prefix: String,
}

#[derive(Debug, Deserialize)]
struct WeightIndex {
    weight_map: BTreeMap<String, String>,
}

impl HfWeights {
    /// Opens the weights of `dir` and finds the base model's prefix (`bert.`, `roberta.`,
    /// `distilbert.` in a task checkpoint; none in a bare `BertModel` save).
    pub(super) fn open(dir: &Path, family: Family) -> Result<Self, ExportError> {
        let index_path = dir.join("model.safetensors.index.json");
        let single = dir.join("model.safetensors");
        let mut owner = HashMap::new();
        let files = if index_path.is_file() {
            let index: WeightIndex = read_json(&index_path)?;
            let mut shards: Vec<String> = index.weight_map.values().cloned().collect();
            shards.sort();
            shards.dedup();
            for (name, shard) in &index.weight_map {
                let at = shards.iter().position(|s| s == shard).unwrap_or(0);
                owner.insert(name.clone(), at);
            }
            shards
                .iter()
                .map(|s| MappedSafetensors::open(&dir.join(s)))
                .collect::<Result<Vec<_>, _>>()?
        } else if single.is_file() {
            let file = MappedSafetensors::open(&single)?;
            for name in file.tensors()?.names() {
                owner.insert(name.to_string(), 0);
            }
            vec![file]
        } else {
            return Err(no_safetensors(dir));
        };
        let base = match family {
            Family::Bert => "bert.",
            Family::Roberta => "roberta.",
            Family::Distilbert => "distilbert.",
        };
        let prefix = [base, ""]
            .into_iter()
            .find(|p| owner.contains_key(&format!("{p}embeddings.word_embeddings.weight")))
            .ok_or_else(|| {
                ExportError::Invalid("no `embeddings.word_embeddings.weight` tensor".into())
            })?
            .to_string();
        Ok(Self {
            files,
            owner,
            prefix,
        })
    }

    /// A base-model tensor by its name under the prefix.
    pub(super) fn base(&self, name: &str) -> Result<(Vec<usize>, Vec<f32>), ExportError> {
        self.raw(&format!("{}{name}", self.prefix))
    }

    /// A tensor by its full name (the task heads sit outside the base model's prefix, except
    /// BERT's pooler).
    pub(super) fn raw(&self, full: &str) -> Result<(Vec<usize>, Vec<f32>), ExportError> {
        let file = self
            .owner
            .get(full)
            .and_then(|i| self.files.get(*i))
            .ok_or_else(|| ExportError::Invalid(format!("checkpoint has no tensor `{full}`")))?;
        Ok(file.f32(full)?)
    }

    /// The prefix the base model's tensors carry.
    pub(super) fn prefix(&self) -> &str {
        &self.prefix
    }
}

/// The error for a folder with weights in pickle form only (FD-4: converted once, never read).
pub(super) fn no_safetensors(dir: &Path) -> ExportError {
    if dir.join("pytorch_model.bin").is_file() {
        ExportError::Unsupported(format!(
            "{}: pickle-only weights (pytorch_model.bin); convert them to safetensors first \
             (scripts/model_parity/convert_for_mirror.py, plan FD-4)",
            dir.display()
        ))
    } else {
        ExportError::Invalid(format!("{}: no model.safetensors", dir.display()))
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
