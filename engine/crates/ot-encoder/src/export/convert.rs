//! Checkpoint tensors to the layout of [`crate::layout`]: renamed per family, Q/K/V fused,
//! MPNet's relative bias table transposed to the kernel's `[heads][buckets]`.

use ot_whisper::st::MappedSafetensors;

use super::ExportError;
use ot_whisper::export::snapshot::HfWeights;

use super::hf::no_safetensors;
use crate::config::{Dims, Family, Relative};
use crate::head::Head;
use crate::layout::{self, part};

/// One converted tensor: name, shape, values.
pub(super) type Tensor = (String, Vec<usize>, Vec<f32>);

/// The error for a text-model path handed an audio family.
fn audio_family() -> ExportError {
    ExportError::Unsupported("wav2vec2 converts in export::wav2vec2".into())
}

/// The checkpoint names of one layer's tensors, per family.
struct LayerNames {
    q: &'static str,
    k: &'static str,
    v: &'static str,
    out: &'static str,
    attn_ln: &'static str,
    fc1: &'static str,
    fc2: &'static str,
    mlp_ln: &'static str,
}

const BERT_LAYER: LayerNames = LayerNames {
    q: "attention.self.query",
    k: "attention.self.key",
    v: "attention.self.value",
    out: "attention.output.dense",
    attn_ln: "attention.output.LayerNorm",
    fc1: "intermediate.dense",
    fc2: "output.dense",
    mlp_ln: "output.LayerNorm",
};

const MPNET_LAYER: LayerNames = LayerNames {
    q: "attention.attn.q",
    k: "attention.attn.k",
    v: "attention.attn.v",
    out: "attention.attn.o",
    attn_ln: "attention.LayerNorm",
    fc1: "intermediate.dense",
    fc2: "output.dense",
    mlp_ln: "output.LayerNorm",
};

const DEBERTA_LAYER: LayerNames = LayerNames {
    q: "attention.self.query_proj",
    k: "attention.self.key_proj",
    v: "attention.self.value_proj",
    out: "attention.output.dense",
    attn_ln: "attention.output.LayerNorm",
    fc1: "intermediate.dense",
    fc2: "output.dense",
    mlp_ln: "output.LayerNorm",
};

const DISTILBERT_LAYER: LayerNames = LayerNames {
    q: "attention.q_lin",
    k: "attention.k_lin",
    v: "attention.v_lin",
    out: "attention.out_lin",
    attn_ln: "sa_layer_norm",
    fc1: "ffn.lin1",
    fc2: "ffn.lin2",
    mlp_ln: "output_layer_norm",
};

/// What the export converts: family, dimensions, head and relative attention.
pub(super) type Model<'a> = (Family, &'a Dims, &'a Head, Option<&'a Relative>);

/// Every tensor of the export, in layout order, each checked against the layout's shape.
pub(super) fn convert(
    (family, dims, head, relative): Model<'_>,
    weights: &HfWeights,
    dense_dirs: &[std::path::PathBuf],
) -> Result<Vec<Tensor>, ExportError> {
    let mut by_name = encoder_tensors(family, dims, weights)?;
    by_name.extend(relative_tensors(relative, dims, weights)?);
    by_name.extend(head_tensors(family, head, weights, dense_dirs)?);
    let mut out = Vec::new();
    for (name, shape) in layout::tensor_shapes(family, dims, head, relative) {
        let at = by_name
            .iter()
            .position(|(n, _, _)| *n == name)
            .ok_or_else(|| ExportError::Invalid(format!("no tensor converts to `{name}`")))?;
        let (name, got, values) = by_name.swap_remove(at);
        if got != shape {
            return Err(ExportError::Invalid(format!(
                "`{name}` has shape {got:?}, the config gives {shape:?}"
            )));
        }
        out.push((name, got, values));
    }
    Ok(out)
}

fn encoder_tensors(family: Family, dims: &Dims, w: &HfWeights) -> Result<Vec<Tensor>, ExportError> {
    let mut out = Vec::new();
    let mut take = |name: String, src: &str| -> Result<(), ExportError> {
        let (shape, values) = w.f32(src)?;
        out.push((name, shape, values));
        Ok(())
    };
    take(layout::EMB_WORD.into(), "embeddings.word_embeddings.weight")?;
    if family.has_position_table() {
        take(
            layout::EMB_POS.into(),
            "embeddings.position_embeddings.weight",
        )?;
    }
    if family.has_token_types() {
        take(
            layout::EMB_TYPE.into(),
            "embeddings.token_type_embeddings.weight",
        )?;
    }
    take(layout::EMB_LN_W.into(), "embeddings.LayerNorm.weight")?;
    take(layout::EMB_LN_B.into(), "embeddings.LayerNorm.bias")?;
    let (stack, names) = match family {
        Family::Distilbert => ("transformer.layer", &DISTILBERT_LAYER),
        Family::Bert | Family::Roberta => ("encoder.layer", &BERT_LAYER),
        Family::Mpnet => ("encoder.layer", &MPNET_LAYER),
        Family::DebertaV2 => ("encoder.layer", &DEBERTA_LAYER),
        Family::Wav2vec2 => return Err(audio_family()),
    };
    for i in 0..dims.num_layers {
        let src = |m: &str, p: &str| format!("{stack}.{i}.{m}.{p}");
        let fused_w = fuse(
            w,
            &[
                &src(names.q, "weight"),
                &src(names.k, "weight"),
                &src(names.v, "weight"),
            ],
        )?;
        let fused_b = fuse(
            w,
            &[
                &src(names.q, "bias"),
                &src(names.k, "bias"),
                &src(names.v, "bias"),
            ],
        )?;
        take_fused(&mut out, layout::layer(i, part::QKV_W), fused_w);
        take_fused(&mut out, layout::layer(i, part::QKV_B), fused_b);
        for (dst, module, param) in [
            (part::OUT_W, names.out, "weight"),
            (part::OUT_B, names.out, "bias"),
            (part::ATTN_LN_W, names.attn_ln, "weight"),
            (part::ATTN_LN_B, names.attn_ln, "bias"),
            (part::FC1_W, names.fc1, "weight"),
            (part::FC1_B, names.fc1, "bias"),
            (part::FC2_W, names.fc2, "weight"),
            (part::FC2_B, names.fc2, "bias"),
            (part::MLP_LN_W, names.mlp_ln, "weight"),
            (part::MLP_LN_B, names.mlp_ln, "bias"),
        ] {
            let (shape, values) = w.f32(&src(module, param))?;
            out.push((layout::layer(i, dst), shape, values));
        }
    }
    Ok(out)
}

/// MPNet's bias table, transposed from `[buckets, heads]` to `[heads, buckets]`; DeBERTa-v2's
/// relative embeddings and their layer norm as stored.
fn relative_tensors(
    relative: Option<&Relative>,
    dims: &Dims,
    w: &HfWeights,
) -> Result<Vec<Tensor>, ExportError> {
    Ok(match relative {
        None => Vec::new(),
        Some(Relative::Buckets { buckets, .. }) => {
            let (shape, values) = w.f32("encoder.relative_attention_bias.weight")?;
            let heads = dims.num_heads;
            if shape != [*buckets, heads] {
                return Err(ExportError::Invalid(format!(
                    "relative_attention_bias has shape {shape:?}, not [{buckets}, {heads}]"
                )));
            }
            let transposed = (0..heads)
                .flat_map(|h| (0..*buckets).map(move |b| (h, b)))
                .map(|(h, b)| values[b * heads + h])
                .collect();
            vec![(layout::REL_BIAS.into(), vec![heads, *buckets], transposed)]
        }
        Some(Relative::Disentangled { .. }) => {
            let mut out = Vec::new();
            for (name, src) in [
                (layout::REL_EMB, "encoder.rel_embeddings.weight"),
                (layout::REL_LN_W, "encoder.LayerNorm.weight"),
                (layout::REL_LN_B, "encoder.LayerNorm.bias"),
            ] {
                let (shape, values) = w.f32(src)?;
                out.push((name.to_string(), shape, values));
            }
            out
        }
    })
}

fn take_fused(out: &mut Vec<Tensor>, name: String, (shape, values): (Vec<usize>, Vec<f32>)) {
    out.push((name, shape, values));
}

/// Q, K and V stacked along the output dimension: `[3d, d]` from three `[d, d]`, `[3d]` from
/// three `[d]`.
pub(super) fn fuse(
    w: &HfWeights,
    names: &[&str; 3],
) -> Result<(Vec<usize>, Vec<f32>), ExportError> {
    let mut values = Vec::new();
    let mut shape: Option<Vec<usize>> = None;
    for name in names {
        let (s, v) = w.f32(name)?;
        if shape.as_ref().is_some_and(|first| *first != s) {
            return Err(ExportError::Invalid(format!(
                "`{name}` differs in shape from Q"
            )));
        }
        shape.get_or_insert(s);
        values.extend(v);
    }
    let mut shape = shape.unwrap_or_default();
    if let Some(rows) = shape.first_mut() {
        *rows *= 3;
    }
    Ok((shape, values))
}

fn head_tensors(
    family: Family,
    head: &Head,
    w: &HfWeights,
    dense_dirs: &[std::path::PathBuf],
) -> Result<Vec<Tensor>, ExportError> {
    let mut out = Vec::new();
    match head {
        Head::Classify { .. } => {
            // BertPooler sits inside the base model (`bert.pooler`); the RoBERTa/XLM-R head is
            // `classifier.dense` + `classifier.out_proj`; DistilBERT's is `pre_classifier` +
            // `classifier`.
            let bert_pool = format!("{}pooler.dense", w.prefix());
            let (pool, cls) = match family {
                Family::Bert => (bert_pool.as_str(), "classifier"),
                Family::Roberta => ("classifier.dense", "classifier.out_proj"),
                Family::Distilbert => ("pre_classifier", "classifier"),
                Family::Mpnet | Family::DebertaV2 => {
                    return Err(ExportError::Unsupported(format!(
                        "a {family:?} sequence classifier (no app model is one)"
                    )));
                }
                Family::Wav2vec2 => return Err(audio_family()),
            };
            for (dst, src) in [
                (layout::HEAD_POOL_W, format!("{pool}.weight")),
                (layout::HEAD_POOL_B, format!("{pool}.bias")),
                (layout::HEAD_CLS_W, format!("{cls}.weight")),
                (layout::HEAD_CLS_B, format!("{cls}.bias")),
            ] {
                let (shape, values) = w.f32_full(&src)?;
                out.push((dst.to_string(), shape, values));
            }
        }
        Head::MeanClassify { .. } | Head::Ctc { .. } => return Err(audio_family()),
        Head::Tokens => {}
        Head::Span { .. } => out.extend(super::gliner::tensors(w)?),
        Head::Embed { dense, .. } => {
            for (k, (layer, dir)) in dense.iter().zip(dense_dirs).enumerate() {
                let path = dir.join("model.safetensors");
                if !path.is_file() {
                    return Err(no_safetensors(dir));
                }
                let file = MappedSafetensors::open(&path)?;
                let (shape, values) = file.f32("linear.weight")?;
                out.push((layout::dense_w(k), shape, values));
                if layer.bias {
                    let (shape, values) = file.f32("linear.bias")?;
                    out.push((layout::dense_b(k), shape, values));
                }
            }
        }
    }
    Ok(out)
}
