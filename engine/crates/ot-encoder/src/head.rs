//! What a model computes on top of the encoder, as data in the manifest.
//!
//! Three shapes cover every BERT-family model of the app (plan section 3.1, rows 7, 8, 12-14):
//!
//! - a **sequence classifier** (toxicity): the first token through a dense layer and an
//!   activation (`BertPooler`'s tanh, `XLMRobertaClassificationHead`'s tanh, or DistilBERT's
//!   `pre_classifier` ReLU), a linear layer to the labels, and the activation the
//!   `text-classification` pipeline applies (`transformers/pipelines/text_classification.py`
//!   lines 184-189);
//! - a **cross-encoder** (reranker): the same classifier with one label and the activation
//!   `CrossEncoder.get_default_activation_fn` resolves (`cross_encoder/model.py` 406-427),
//!   which for `ms-marco-MiniLM-L-6-v2` is `Identity`, the raw logit;
//! - a **sentence embedding** (search): sentence-transformers' `Pooling`, then any `Dense`
//!   layers, then `Normalize` when the model lists it (`modules.json`).

use serde::{Deserialize, Serialize};

/// The activation after a classifier's linear layer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Activation {
    /// Per label, `1 / (1 + e^-x)`: multi-label models and one-label pipelines.
    Sigmoid,
    /// Over the labels of a row: single-label models.
    Softmax,
    /// The raw logit: regression models and cross-encoders configured with `Identity`.
    Identity,
}

/// The nonlinearity between the pooling dense layer and the classifier.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum PoolerActivation {
    /// BERT's pooler and the RoBERTa/XLM-R classification head.
    Tanh,
    /// DistilBERT's `pre_classifier` (`DistilBertForSequenceClassification.forward`).
    Relu,
}

/// sentence-transformers pooling modes this runtime runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Pooling {
    /// Mean over the valid tokens (`_forward_padded`, mode `mean`).
    Mean,
    /// The first valid token (mode `cls`).
    Cls,
    /// Element-wise maximum over the valid tokens (mode `max`).
    Max,
}

/// The activation of a sentence-transformers `Dense` layer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum DenseActivation {
    /// `torch.nn.Tanh` (the module's default; distiluse uses it).
    Tanh,
    /// `torch.nn.Identity`.
    Identity,
}

/// One sentence-transformers `Dense` layer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct DenseLayer {
    /// Input width.
    pub in_features: usize,
    /// Output width.
    pub out_features: usize,
    /// Whether the layer has a bias.
    pub bias: bool,
    /// The activation after it.
    pub activation: DenseActivation,
}

/// The head of an exported model.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Head {
    /// A sequence classifier or cross-encoder: one score per label and row.
    Classify {
        /// The nonlinearity after the pooling dense layer.
        pooler: PoolerActivation,
        /// Label names in logit order (`id2label`).
        labels: Vec<String>,
        /// The activation applied to the logits.
        activation: Activation,
    },
    /// An audio classifier (`Wav2Vec2ForSequenceClassification`): `projector` per frame, the mean
    /// over frames, then the classifier and the activation. Its weights reuse the classifier's
    /// names: `head.pool.*` is the projector `[proj, d]`, `head.cls.*` the classifier
    /// `[labels, proj]`.
    MeanClassify {
        /// The projector's width (`classifier_proj_size`).
        proj: usize,
        /// Label names in logit order (`id2label`).
        labels: Vec<String>,
        /// The activation applied to the logits.
        activation: Activation,
    },
    /// A CTC head (`Wav2Vec2ForCTC.lm_head`, transformers 5.10.4): a linear layer from the last
    /// hidden state of every frame to the vocabulary, the raw logits `[Σ frames][vocab]`. Its
    /// weights reuse the classifier's names: `head.cls.*` is `lm_head` `[vocab, d]`.
    Ctc {
        /// The tokenizer's tokens in id order (`vocab.json`).
        vocab: Vec<String>,
        /// The CTC blank's id (`config.pad_token_id`, the blank `Wav2Vec2ForCTC` trains with).
        blank: u32,
    },
    /// A backbone: the last hidden state of every valid token, `[Σ len][d]`, for a head this
    /// runtime does not compute itself.
    Tokens,
    /// GLiNER's uni-encoder span head (gliner 0.2.30 `UniEncoderSpanModel`, `span_mode =
    /// markerV0`, `subtoken_pooling = first`, `embed_ent_token = true`, one BiLSTM layer): the
    /// first sub-token of each word through the BiLSTM, `SpanMarkerV0` over every span of up to
    /// `max_width` words, the `<<ENT>>` hidden states through `prompt_rep_layer`, and their dot
    /// products ([`crate::span`]). As an [`crate::EncoderBackend`] the model returns the
    /// backbone's hidden states, as [`Head::Tokens`]; the span scores come from a
    /// [`crate::span::SpanBackend`].
    Span {
        /// `max_width`: spans of 1 to `max_width` words.
        max_width: usize,
        /// `class_token_index`: the `<<ENT>>` id whose hidden states stand for the labels.
        class_token: u32,
    },
    /// A sentence-transformers embedding: one vector per row.
    Embed {
        /// The pooling mode.
        pooling: Pooling,
        /// `Dense` layers after pooling, in order.
        dense: Vec<DenseLayer>,
        /// Whether `Normalize` follows (L2, epsilon 1e-12 as `F.normalize`).
        normalize: bool,
    },
}

impl Head {
    /// The width of one row of output: labels or embedding dimensions.
    #[must_use]
    pub fn output_width(&self, hidden_size: usize) -> usize {
        match self {
            Self::Classify { labels, .. } | Self::MeanClassify { labels, .. } => labels.len(),
            Self::Ctc { vocab, .. } => vocab.len(),
            Self::Embed { dense, .. } => dense.last().map_or(hidden_size, |l| l.out_features),
            Self::Tokens | Self::Span { .. } => hidden_size,
        }
    }

    /// Whether the head runs on an audio model (a wav2vec2 front end).
    #[must_use]
    pub const fn is_audio(&self) -> bool {
        matches!(self, Self::MeanClassify { .. } | Self::Ctc { .. })
    }

    /// Checks label count and that the dense layers chain from the model width.
    ///
    /// # Errors
    ///
    /// A message naming the first inconsistency.
    pub fn validate(&self, hidden_size: usize) -> Result<(), String> {
        match self {
            Self::Classify { labels, .. } | Self::MeanClassify { labels, .. }
                if labels.is_empty() =>
            {
                Err("a classifier with no labels".into())
            }
            Self::MeanClassify { proj: 0, .. } => Err("a projector of width zero".into()),
            Self::Ctc { vocab, blank }
                if usize::try_from(*blank).map_or(true, |b| b >= vocab.len()) =>
            {
                Err(format!(
                    "a CTC blank {blank} outside a vocabulary of {}",
                    vocab.len()
                ))
            }
            Self::Ctc { .. } => Ok(()),
            Self::MeanClassify { .. } => Ok(()),
            Self::Classify { .. } | Self::Tokens => Ok(()),
            Self::Span { max_width: 0, .. } => Err("a span head with max_width 0".into()),
            Self::Span { .. } if !hidden_size.is_multiple_of(2) => {
                Err(format!("a BiLSTM over an odd width {hidden_size}"))
            }
            Self::Span { .. } => Ok(()),
            Self::Embed { dense, .. } => {
                let mut width = hidden_size;
                for (k, layer) in dense.iter().enumerate() {
                    if layer.in_features != width || layer.out_features == 0 {
                        return Err(format!(
                            "dense layer {k} maps {} -> {}, but its input is {width} wide",
                            layer.in_features, layer.out_features
                        ));
                    }
                    width = layer.out_features;
                }
                Ok(())
            }
        }
    }
}
