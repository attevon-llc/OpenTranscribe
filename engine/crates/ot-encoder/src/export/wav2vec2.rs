//! A Hugging Face `Wav2Vec2ForSequenceClassification` or `Wav2Vec2ForCTC` snapshot to the
//! runtime's layout.
//!
//! Reads `config.json` (`Wav2Vec2Config`, transformers 5.10.4), `preprocessor_config.json`
//! (`Wav2Vec2FeatureExtractor`: `do_normalize`, `sampling_rate`), for a CTC model `vocab.json`
//! (`Wav2Vec2CTCTokenizer`'s token → id map), and the safetensors weights, and produces the
//! tensors of [`crate::layout::w2v`]: convolution weights tap-major
//! ([`ot_whisper::layout::conv_tap_major`], the one copy of that permutation), the positional
//! convolution's weight norm folded into a plain weight, Q/K/V fused as for BERT.
//!
//! Only the configuration the gender model and `facebook/wav2vec2-base-960h` have is accepted
//! (group norm on the first convolution, no convolution bias, post-LN layers, exact GELU, no
//! weighted layer sum, no adapter, single-label classification or CTC); anything else is refused
//! by name rather than run wrongly.

use std::collections::BTreeMap;
use std::path::Path;

use ot_whisper::export::snapshot::{HfWeights, read_json};
use ot_whisper::layout::conv_tap_major;
use serde::Deserialize;

use super::ExportError;
use super::convert::{Tensor, fuse};
use super::hf::{labels_of, no_safetensors};
use crate::audio::{AudioDims, ConvLayer, MAX_CLIP_SECONDS};
use crate::config::{Dims, Family};
use crate::head::{Activation, Head};
use crate::layout::{self, part, w2v};

/// `config.json`, the fields the runtime reads.
#[derive(Debug, Deserialize)]
struct W2vConfig {
    #[serde(default)]
    architectures: Vec<String>,
    hidden_size: usize,
    num_hidden_layers: usize,
    num_attention_heads: usize,
    intermediate_size: usize,
    layer_norm_eps: f64,
    hidden_act: String,
    feat_extract_activation: String,
    feat_extract_norm: String,
    #[serde(default)]
    do_stable_layer_norm: bool,
    conv_dim: Vec<usize>,
    conv_kernel: Vec<usize>,
    conv_stride: Vec<usize>,
    #[serde(default)]
    conv_bias: bool,
    num_conv_pos_embeddings: usize,
    num_conv_pos_embedding_groups: usize,
    /// The classifier's projector width; a CTC model has none.
    #[serde(default)]
    classifier_proj_size: Option<usize>,
    /// The vocabulary size of a CTC model's `lm_head`.
    #[serde(default)]
    vocab_size: Option<usize>,
    /// The CTC blank (`Wav2Vec2ForCTC` passes `blank=self.config.pad_token_id`).
    #[serde(default)]
    pad_token_id: Option<u32>,
    #[serde(default)]
    id2label: BTreeMap<String, String>,
    #[serde(default)]
    use_weighted_layer_sum: bool,
    #[serde(default)]
    add_adapter: bool,
    problem_type: Option<String>,
}

/// `preprocessor_config.json`.
#[derive(Debug, Deserialize)]
struct Preprocessor {
    #[serde(default = "yes")]
    do_normalize: bool,
    sampling_rate: u32,
    #[serde(default = "one")]
    feature_size: usize,
}

fn yes() -> bool {
    true
}

fn one() -> usize {
    1
}

/// What the snapshot's JSON files say: everything of the manifest but the tensors.
pub(super) struct Described {
    pub(super) dims: Dims,
    pub(super) audio: AudioDims,
    pub(super) head: Head,
    pub(super) max_seq_length: usize,
    task: Task,
}

/// What [`export`] hands back to the shared exporter.
pub(super) struct Converted {
    pub(super) described: Described,
    pub(super) tensors: Vec<Tensor>,
}

/// The two task heads this exporter reads.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Task {
    /// `Wav2Vec2ForSequenceClassification`: `projector` and `classifier`.
    Classify,
    /// `Wav2Vec2ForCTC`: `lm_head`.
    Ctc,
}

impl W2vConfig {
    /// The task of the snapshot's architecture.
    fn task(&self) -> Result<Task, ExportError> {
        let has = |name: &str| self.architectures.iter().any(|a| a == name);
        match (
            has("Wav2Vec2ForSequenceClassification"),
            has("Wav2Vec2ForCTC"),
        ) {
            (true, false) => Ok(Task::Classify),
            (false, true) => Ok(Task::Ctc),
            _ => Err(ExportError::Unsupported(format!(
                "architectures {:?} (one of Wav2Vec2ForSequenceClassification, Wav2Vec2ForCTC)",
                self.architectures
            ))),
        }
    }

    /// Refuses every configuration the reference and the device path do not implement.
    fn check(&self) -> Result<(), ExportError> {
        let unsupported = |what: String| Err(ExportError::Unsupported(what));
        if self.feat_extract_norm != "group" || self.conv_bias || self.do_stable_layer_norm {
            return unsupported(format!(
                "feat_extract_norm `{}`, conv_bias {}, do_stable_layer_norm {} (group, false, false only)",
                self.feat_extract_norm, self.conv_bias, self.do_stable_layer_norm
            ));
        }
        if self.hidden_act != "gelu" || self.feat_extract_activation != "gelu" {
            return unsupported(format!(
                "activations `{}` / `{}` (only exact-erf `gelu`)",
                self.hidden_act, self.feat_extract_activation
            ));
        }
        if self.use_weighted_layer_sum || self.add_adapter {
            return unsupported("a weighted layer sum or an adapter".into());
        }
        if let Some(kind) = self
            .problem_type
            .as_deref()
            .filter(|k| *k != "single_label_classification")
        {
            return unsupported(format!("problem_type `{kind}`"));
        }
        let n = self.conv_dim.len();
        if n == 0 || self.conv_kernel.len() != n || self.conv_stride.len() != n {
            return Err(ExportError::Invalid(
                "conv_dim, conv_kernel and conv_stride differ in length".into(),
            ));
        }
        Ok(())
    }

    fn audio(&self, pre: &Preprocessor) -> Result<AudioDims, ExportError> {
        if pre.feature_size != 1 {
            return Err(ExportError::Unsupported(format!(
                "feature_size {} (mono only)",
                pre.feature_size
            )));
        }
        let conv = (0..self.conv_dim.len())
            .map(|i| ConvLayer {
                channels: self.conv_dim[i],
                kernel: self.conv_kernel[i],
                stride: self.conv_stride[i],
            })
            .collect();
        let audio = AudioDims {
            conv,
            pos_conv_kernel: self.num_conv_pos_embeddings,
            pos_conv_groups: self.num_conv_pos_embedding_groups,
            sampling_rate: pre.sampling_rate,
            normalize: pre.do_normalize,
        };
        audio
            .validate(self.hidden_size)
            .map_err(ExportError::Invalid)?;
        Ok(audio)
    }
}

/// The snapshot in `dir` from `config.json`, `preprocessor_config.json` and (CTC) `vocab.json`,
/// without reading the weights: what the engine leases for the model is known before it loads.
pub(super) fn describe(dir: &Path) -> Result<Described, ExportError> {
    let config: W2vConfig = read_json(&dir.join("config.json"))?;
    let task = config.task()?;
    config.check()?;
    let pre: Preprocessor = read_json(&dir.join("preprocessor_config.json"))?;
    let audio = config.audio(&pre)?;
    let dims = Dims {
        hidden_size: config.hidden_size,
        num_layers: config.num_hidden_layers,
        num_heads: config.num_attention_heads,
        intermediate_size: config.intermediate_size,
        vocab_size: 0,
        max_position_embeddings: 0,
        type_vocab_size: 0,
        layer_norm_eps: config.layer_norm_eps,
        pad_token_id: 0,
    };
    dims.validate(Family::Wav2vec2)
        .map_err(ExportError::Invalid)?;
    let head = match task {
        Task::Classify => Head::MeanClassify {
            proj: config.classifier_proj_size.ok_or_else(|| {
                ExportError::Invalid("a classifier without classifier_proj_size".into())
            })?,
            labels: labels_of(&config.id2label)?,
            // `SpeakerAttributeService._run_inference`: `softmax(logits, dim=1)`.
            activation: Activation::Softmax,
        },
        Task::Ctc => ctc_head(dir, &config)?,
    };
    Ok(Described {
        max_seq_length: MAX_CLIP_SECONDS * pre.sampling_rate as usize,
        dims,
        audio,
        head,
        task,
    })
}

/// Converts the snapshot in `dir`.
pub(super) fn export(dir: &Path) -> Result<Converted, ExportError> {
    let described = describe(dir)?;
    let Described {
        dims, audio, task, ..
    } = &described;
    if !dir.join("model.safetensors").is_file()
        && !dir.join("model.safetensors.index.json").is_file()
    {
        return Err(no_safetensors(dir));
    }
    let weights = HfWeights::open(
        dir,
        &["wav2vec2.", ""],
        "feature_extractor.conv_layers.0.conv.weight",
    )?;
    let mut tensors = front_tensors(audio, &weights)?;
    tensors.extend(layer_tensors(dims, &weights)?);
    let head_tensors: &[(&str, &str)] = match task {
        Task::Classify => &[
            (layout::HEAD_POOL_W, "projector.weight"),
            (layout::HEAD_POOL_B, "projector.bias"),
            (layout::HEAD_CLS_W, "classifier.weight"),
            (layout::HEAD_CLS_B, "classifier.bias"),
        ],
        Task::Ctc => &[
            (layout::HEAD_CLS_W, "lm_head.weight"),
            (layout::HEAD_CLS_B, "lm_head.bias"),
        ],
    };
    for &(dst, src) in head_tensors {
        let (shape, values) = weights.f32_full(src)?;
        tensors.push((dst.to_string(), shape, values));
    }
    Ok(Converted { described, tensors })
}

/// A CTC model's head: `vocab.json` (token → id) inverted into id order, checked against
/// `vocab_size`, and the blank `pad_token_id`.
fn ctc_head(dir: &Path, config: &W2vConfig) -> Result<Head, ExportError> {
    let ids: BTreeMap<String, u32> = read_json(&dir.join("vocab.json"))?;
    let size = config
        .vocab_size
        .ok_or_else(|| ExportError::Invalid("a CTC model without vocab_size".into()))?;
    let mut vocab = vec![None; size];
    for (token, id) in ids {
        let slot = usize::try_from(id)
            .ok()
            .and_then(|i| vocab.get_mut(i))
            .ok_or_else(|| {
                ExportError::Invalid(format!("vocab.json: `{token}` has id {id} >= {size}"))
            })?;
        if slot.replace(token.clone()).is_some() {
            return Err(ExportError::Invalid(format!(
                "vocab.json: id {id} is given twice (`{token}`)"
            )));
        }
    }
    let vocab = vocab
        .into_iter()
        .enumerate()
        .map(|(i, t)| t.ok_or_else(|| ExportError::Invalid(format!("vocab.json: no token {i}"))))
        .collect::<Result<Vec<_>, _>>()?;
    let blank = config
        .pad_token_id
        .ok_or_else(|| ExportError::Invalid("a CTC model without pad_token_id".into()))?;
    let head = Head::Ctc { vocab, blank };
    head.validate(config.hidden_size)
        .map_err(ExportError::Invalid)?;
    Ok(head)
}

fn front_tensors(audio: &AudioDims, w: &HfWeights) -> Result<Vec<Tensor>, ExportError> {
    let mut out = Vec::new();
    let mut take = |name: &str, src: &str| -> Result<(), ExportError> {
        let (shape, values) = w.f32(src)?;
        out.push((name.to_string(), shape, values));
        Ok(())
    };
    take(
        w2v::CONV_NORM_W,
        "feature_extractor.conv_layers.0.layer_norm.weight",
    )?;
    take(
        w2v::CONV_NORM_B,
        "feature_extractor.conv_layers.0.layer_norm.bias",
    )?;
    take(w2v::PROJ_LN_W, "feature_projection.layer_norm.weight")?;
    take(w2v::PROJ_LN_B, "feature_projection.layer_norm.bias")?;
    take(w2v::PROJ_W, "feature_projection.projection.weight")?;
    take(w2v::PROJ_B, "feature_projection.projection.bias")?;
    take(w2v::POS_CONV_B, "encoder.pos_conv_embed.conv.bias")?;
    take(w2v::ENC_LN_W, "encoder.layer_norm.weight")?;
    take(w2v::ENC_LN_B, "encoder.layer_norm.bias")?;
    for i in 0..audio.conv.len() {
        let (shape, values) = w.f32(&format!("feature_extractor.conv_layers.{i}.conv.weight"))?;
        let [c_out, c_in, k] = shape[..] else {
            return Err(ExportError::Invalid(format!(
                "conv {i} weight has shape {shape:?}"
            )));
        };
        let tap = conv_tap_major(&values, c_out, c_in, k);
        out.push((w2v::conv_w(i), vec![c_out, k * c_in], tap));
    }
    out.push(pos_conv(w)?);
    Ok(out)
}

/// The positional convolution's weight: the weight-norm parametrisation folded
/// ([`fold_weight_norm`]) and made tap-major per group, `[d, k · d / groups]`.
fn pos_conv(w: &HfWeights) -> Result<Tensor, ExportError> {
    let base = "encoder.pos_conv_embed.conv";
    // `nn.utils.parametrizations.weight_norm` (current) or the deprecated `nn.utils.weight_norm`.
    let (g, v) = match w.f32(&format!("{base}.parametrizations.weight.original0")) {
        Ok(g) => (
            g,
            w.f32(&format!("{base}.parametrizations.weight.original1"))?,
        ),
        Err(_) => (
            w.f32(&format!("{base}.weight_g"))?,
            w.f32(&format!("{base}.weight_v"))?,
        ),
    };
    let weight = fold_weight_norm(&g, &v)?;
    let [d, cg, k] = v.0[..] else {
        return Err(ExportError::Invalid(format!(
            "positional conv weight has shape {:?}",
            v.0
        )));
    };
    Ok((
        w2v::POS_CONV_W.into(),
        vec![d, k * cg],
        conv_tap_major(&weight, d, cg, k),
    ))
}

/// `torch._weight_norm(v, g, dim)`: `w = v · g / ‖v‖`, the norm taken over every axis but `dim`,
/// where `dim` is the one axis along which `g` is not 1 (`weight_norm(conv, dim=2)` stores `g`
/// as `[1, 1, k]`). `f64` inside, `f32` out.
///
/// # Errors
///
/// [`ExportError::Invalid`] when `g` and `v` do not make one parametrisation.
pub(crate) fn fold_weight_norm(
    (g_shape, g): &(Vec<usize>, Vec<f32>),
    (v_shape, v): &(Vec<usize>, Vec<f32>),
) -> Result<Vec<f32>, ExportError> {
    let invalid = || {
        ExportError::Invalid(format!(
            "weight norm g {g_shape:?} does not fit v {v_shape:?}"
        ))
    };
    let dims: Vec<usize> = (0..v_shape.len())
        .filter(|&a| g_shape.get(a).copied().unwrap_or(0) != 1)
        .collect();
    let [dim] = dims[..] else {
        return Err(invalid());
    };
    if g_shape.len() != v_shape.len()
        || g_shape[dim] != v_shape[dim]
        || v.len() != v_shape.iter().product::<usize>()
    {
        return Err(invalid());
    }
    // Row-major index of `dim`: stride is the product of the axes after it.
    let stride: usize = v_shape[dim + 1..].iter().product();
    let along = |i: usize| (i / stride) % v_shape[dim];
    let mut norms = vec![0.0f64; v_shape[dim]];
    for (i, x) in v.iter().enumerate() {
        norms[along(i)] += f64::from(*x).powi(2);
    }
    Ok(v.iter()
        .enumerate()
        .map(|(i, x)| {
            let j = along(i);
            (f64::from(*x) * f64::from(g[j]) / norms[j].sqrt()) as f32
        })
        .collect())
}

fn layer_tensors(dims: &Dims, w: &HfWeights) -> Result<Vec<Tensor>, ExportError> {
    let mut out = Vec::new();
    for i in 0..dims.num_layers {
        let src = |m: &str, p: &str| format!("encoder.layers.{i}.{m}.{p}");
        let qkv = |p: &str| {
            [
                src("attention.q_proj", p),
                src("attention.k_proj", p),
                src("attention.v_proj", p),
            ]
        };
        let [q, k, v] = qkv("weight");
        let (shape, values) = fuse(w, &[&q, &k, &v])?;
        out.push((layout::layer(i, part::QKV_W), shape, values));
        let [q, k, v] = qkv("bias");
        let (shape, values) = fuse(w, &[&q, &k, &v])?;
        out.push((layout::layer(i, part::QKV_B), shape, values));
        for (dst, module, param) in [
            (part::OUT_W, "attention.out_proj", "weight"),
            (part::OUT_B, "attention.out_proj", "bias"),
            (part::ATTN_LN_W, "layer_norm", "weight"),
            (part::ATTN_LN_B, "layer_norm", "bias"),
            (part::FC1_W, "feed_forward.intermediate_dense", "weight"),
            (part::FC1_B, "feed_forward.intermediate_dense", "bias"),
            (part::FC2_W, "feed_forward.output_dense", "weight"),
            (part::FC2_B, "feed_forward.output_dense", "bias"),
            (part::MLP_LN_W, "final_layer_norm", "weight"),
            (part::MLP_LN_B, "final_layer_norm", "bias"),
        ] {
            let (shape, values) = w.f32(&src(module, param))?;
            out.push((layout::layer(i, dst), shape, values));
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::fold_weight_norm;

    #[test]
    fn weight_norm_folds_over_every_axis_but_gs() {
        // v [2, 1, 2]: along axis 2 the columns are (3, 4) and (0, 5) -> norms 5 and 5.
        let v = (vec![2, 1, 2], vec![3.0, 0.0, 4.0, 5.0]);
        let g = (vec![1, 1, 2], vec![10.0, 2.0]);
        assert_eq!(fold_weight_norm(&g, &v).unwrap(), vec![6.0, 0.0, 8.0, 2.0]);
        // g along axis 0 instead: rows (3, 0) and (4, 5)
        let g0 = (vec![2, 1, 1], vec![1.0, 1.0]);
        let w0 = fold_weight_norm(&g0, &v).unwrap();
        assert_eq!(w0[..2], [1.0, 0.0]);
        assert!(fold_weight_norm(&(vec![1, 1, 3], vec![1.0; 3]), &v).is_err());
    }
}
