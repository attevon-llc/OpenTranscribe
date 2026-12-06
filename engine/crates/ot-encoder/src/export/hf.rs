//! A Hugging Face BERT-family snapshot: `config.json`, the safetensors weights (read by
//! `ot_whisper::export::snapshot::HfWeights`, shared with Whisper), and for a
//! sentence-transformers model `modules.json` with its module folders.
//!
//! Field references: the `transformers` 5.10.4 configuration classes (`BertConfig`,
//! `XLMRobertaConfig`, `DistilBertConfig`, `MPNetConfig`), the `model.safetensors.index.json` weight map the Hub
//! writes for sharded checkpoints, and sentence-transformers 5.7.0's module files
//! (`modules.json`; `Pooling`'s `config.json` in both the current `pooling_mode` form and the
//! legacy `pooling_mode_*_tokens` booleans; `Dense`'s `config.json` and `model.safetensors`).

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};

use ot_whisper::export::snapshot::{HfWeights, read_json};
use serde::Deserialize;

use super::ExportError;
use crate::config::{Dims, Family, Relative};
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
    // MPNet.
    relative_attention_num_buckets: Option<usize>,
}

fn need(value: Option<usize>, name: &str) -> Result<usize, ExportError> {
    value.ok_or_else(|| ExportError::Invalid(format!("config.json has no `{name}`")))
}

impl HfConfig {
    pub(super) fn family(&self) -> Result<Family, ExportError> {
        Family::from_model_type(&self.model_type)
            .filter(|f| !f.is_audio())
            .ok_or_else(|| {
                ExportError::Unsupported(format!(
                    "model_type `{}` (bert, roberta, xlm-roberta, distilbert, mpnet)",
                    self.model_type
                ))
            })
    }

    pub(super) fn dims(&self, family: Family) -> Result<Dims, ExportError> {
        let act = match family {
            Family::Distilbert => self.activation.as_deref(),
            Family::Bert | Family::Roberta | Family::Mpnet => self.hidden_act.as_deref(),
            Family::Wav2vec2 => {
                return Err(ExportError::Unsupported(
                    "wav2vec2 exports in export::wav2vec2".into(),
                ));
            }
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
                type_vocab_size: match family {
                    // MPNetConfig has no token types.
                    Family::Mpnet => 0,
                    _ => need(self.type_vocab_size, "type_vocab_size")?,
                },
                layer_norm_eps: self.layer_norm_eps.unwrap_or(1e-12),
                pad_token_id: self.pad_token_id.unwrap_or(0),
            }
        };
        // `MPNetEmbeddings.padding_idx = 1` regardless of the config: positions and the mask
        // follow id 1, so another pad id would disagree with the model.
        if family == Family::Mpnet && dims.pad_token_id != 1 {
            return Err(ExportError::Unsupported(format!(
                "MPNet pad_token_id {} (the model hard-codes padding_idx 1)",
                dims.pad_token_id
            )));
        }
        dims.validate(family).map_err(ExportError::Invalid)?;
        Ok(dims)
    }

    /// The relative attention of an MPNet config, `None` for any other family:
    /// `compute_position_bias` always buckets 32 to distance 128, so the table must have 32 rows.
    pub(super) fn relative(&self, family: Family) -> Result<Option<Relative>, ExportError> {
        let refuse = |what: String| Err(ExportError::Unsupported(what));
        match family {
            Family::Mpnet => match self.relative_attention_num_buckets.unwrap_or(32) {
                32 => Ok(Some(Relative::MPNET)),
                n => refuse(format!(
                    "MPNet with {n} relative buckets (the model buckets 32)"
                )),
            },
            _ => Ok(None),
        }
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
        let labels = labels_of(&self.id2label)?;
        Ok(Head::Classify {
            pooler: match family {
                Family::Distilbert => PoolerActivation::Relu,
                Family::Bert | Family::Roberta | Family::Mpnet | Family::Wav2vec2 => {
                    PoolerActivation::Tanh
                }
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

/// The labels of `id2label` in logit order.
///
/// # Errors
///
/// [`ExportError::Invalid`] when the keys are not exactly `0..num_labels`.
pub(super) fn labels_of(id2label: &BTreeMap<String, String>) -> Result<Vec<String>, ExportError> {
    let mut ids: Vec<(usize, &String)> = id2label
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
    Ok(ids.into_iter().map(|(_, v)| v.clone()).collect())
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

/// The base model's prefix in a task checkpoint of `family` (`bert.`, `roberta.`, ...).
pub(super) fn base_prefix(family: Family) -> &'static str {
    match family {
        Family::Bert => "bert.",
        Family::Roberta => "roberta.",
        Family::Distilbert => "distilbert.",
        Family::Wav2vec2 => "wav2vec2.",
        Family::Mpnet => "mpnet.",
    }
}

/// Opens the snapshot's weights through `ot_whisper`'s shared reader, the encoder's tensors
/// under the first of `prefixes` that has them (a task checkpoint's base prefix, `""` for a
/// bare model save). A folder with pickle weights only is refused
/// here, before anything is mapped.
pub(super) fn open_weights(dir: &Path, prefixes: &[&str]) -> Result<HfWeights, ExportError> {
    if !dir.join("model.safetensors").is_file()
        && !dir.join("model.safetensors.index.json").is_file()
    {
        return Err(no_safetensors(dir));
    }
    Ok(HfWeights::open(
        dir,
        prefixes,
        "embeddings.word_embeddings.weight",
    )?)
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
