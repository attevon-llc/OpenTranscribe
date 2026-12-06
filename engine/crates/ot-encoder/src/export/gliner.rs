//! A GLiNER snapshot (`gliner_config.json` and no `config.json`): the DeBERTa backbone under
//! [`GLINER_BACKBONE`] through the ordinary converter, and the span head ([`Head::Span`]) of
//! gliner 0.2.30's `UniEncoderSpanModel` renamed into [`crate::layout::span`].
//!
//! Exactly GLiNER-PII's variant is accepted (`span_mode = markerV0`, `subtoken_pooling =
//! first`, `embed_ent_token = true`, one BiLSTM layer, no fused layers, no post-fusion,
//! no label encoder or decoder, the head as wide as the backbone); any other is refused rather
//! than half-run.

use ot_whisper::export::snapshot::HfWeights;

use super::ExportError;
use super::convert::Tensor;
use super::hf::GlinerConfig;
use crate::head::Head;
use crate::layout::span;

/// The longest row a GLiNER model takes here: gliner 0.2.30 runs a prompt and text of any length
/// (`predict_entities` neither truncates nor pads the tokens, and DeBERTa-v3's relative
/// attention has no position table), so a long whitespace-free piece of Presidio's 250-character
/// chunks (each punctuation mark its own word) can pass 512 tokens; the device's disentangled
/// attention holds rows up to `ot_nn::kernels::deberta::MAX_SEQ`, the largest length bucket.
pub const MAX_TOKENS: usize = 1024;

/// Where GLiNER keeps its backbone's weights (`model.token_rep_layer.bert_layer.model`).
pub(super) const GLINER_BACKBONE: &str = "token_rep_layer.bert_layer.model.";

/// The checkpoint's names of the four projections, in [`span::PROJECTIONS`] order.
const PROJECTIONS: [&str; 4] = [
    "span_rep_layer.span_rep_layer.project_start",
    "span_rep_layer.span_rep_layer.project_end",
    "span_rep_layer.span_rep_layer.out_project",
    "prompt_rep_layer",
];

fn refuse(what: String) -> ExportError {
    ExportError::Unsupported(format!(
        "GLiNER {what} (only GLiNER-PII's span variant runs)"
    ))
}

/// The span head `gliner` describes, after checking it is the supported variant at width `d`.
///
/// # Errors
///
/// [`ExportError::Unsupported`] naming the first setting outside GLiNER-PII's variant;
/// [`ExportError::Invalid`] when `max_width` or `class_token_index` is missing.
pub(super) fn head(gliner: &GlinerConfig, d: usize) -> Result<Head, ExportError> {
    let text = |v: &Option<String>, default: &str| v.clone().unwrap_or_else(|| default.into());
    let mode = text(&gliner.span_mode, "markerV0");
    if mode != "markerV0" {
        return Err(refuse(format!("span_mode `{mode}`")));
    }
    let pooling = text(&gliner.subtoken_pooling, "first");
    if pooling != "first" {
        return Err(refuse(format!("subtoken_pooling `{pooling}`")));
    }
    if gliner.embed_ent_token == Some(false) {
        return Err(refuse("embed_ent_token = false".into()));
    }
    let rnn = gliner.num_rnn_layers.unwrap_or(1);
    if rnn != 1 {
        return Err(refuse(format!("num_rnn_layers = {rnn}")));
    }
    if gliner.fuse_layers == Some(true) {
        return Err(refuse("fuse_layers = true".into()));
    }
    let set = |v: &Option<serde_json::Value>| v.as_ref().is_some_and(|v| !v.is_null());
    if set(&gliner.post_fusion_schema) || set(&gliner.labels_encoder) || set(&gliner.labels_decoder)
    {
        return Err(refuse("post-fusion, label encoder or decoder".into()));
    }
    if let Some(h) = gliner.hidden_size.filter(|&h| h != d) {
        return Err(refuse(format!(
            "hidden_size {h} over a {d}-wide backbone (a projection)"
        )));
    }
    let missing = |name: &str| ExportError::Invalid(format!("gliner_config.json has no `{name}`"));
    Ok(Head::Span {
        max_width: gliner.max_width.ok_or_else(|| missing("max_width"))?,
        class_token: gliner
            .class_token_index
            .ok_or_else(|| missing("class_token_index"))?,
    })
}

/// The head's tensors from `weights`, renamed into [`layout::span`] (the converter checks
/// their shapes against [`layout::span_shapes`]).
///
/// # Errors
///
/// [`ExportError::Invalid`] for a missing tensor; [`ExportError::Weights`] when the file cannot
/// be read.
pub(super) fn tensors(weights: &HfWeights) -> Result<Vec<Tensor>, ExportError> {
    let mut sources = Vec::new();
    for reverse in [false, true] {
        let suffix = if reverse { "_reverse" } else { "" };
        for (part, torch) in span::LSTM_PARTS.iter().zip([
            "weight_ih_l0",
            "weight_hh_l0",
            "bias_ih_l0",
            "bias_hh_l0",
        ]) {
            sources.push((
                span::lstm(reverse, part),
                format!("rnn.lstm.{torch}{suffix}"),
            ));
        }
    }
    for (stage, torch) in span::PROJECTIONS.iter().zip(PROJECTIONS) {
        // `create_projection_layer`: Linear (0), ReLU (1), Dropout (2), Linear (3).
        for (k, index) in [(0, 0), (1, 3)] {
            sources.push((span::w(stage, k), format!("{torch}.{index}.weight")));
            sources.push((span::b(stage, k), format!("{torch}.{index}.bias")));
        }
    }
    sources
        .into_iter()
        .map(|(name, torch)| {
            let (shape, values) = weights.f32_full(&torch)?;
            Ok((name, shape, values))
        })
        .collect()
}
