//! The exported tensor layout: one name and one shape per tensor, the only place they are spelled.
//!
//! The exporter writes these tensors, the loader checks a file against them, and the reference
//! and the backends read them by these names. Matrices are row-major `[outputs, inputs]`, as
//! PyTorch's `nn.Linear` stores them and as cuBLASLt's `Matmul::linear` reads its `b` operand
//! (cudakit guide section 5), the convention of `ot_whisper::layout`.
//!
//! One change against the checkpoint: self-attention's Q, K and V are one `[3d, d]` matrix with a
//! `[3d]` bias, rows `[Q; K; V]`, so one GEMM produces all three and the flash kernels read the
//! fused output. Every family maps to the same names; the head tensors depend
//! on the [`Head`].

use crate::audio::AudioDims;
use crate::config::{Dims, Family, Relative};
use crate::head::Head;
use crate::manifest::Manifest;

/// Names of the per-layer tensors under `layer.<i>.`.
pub mod part {
    /// Fused self-attention projection, `[3d, d]`, rows Q then K then V.
    pub(crate) const QKV_W: &str = "qkv.w";
    /// Fused self-attention bias, `[3d]`.
    pub(crate) const QKV_B: &str = "qkv.b";
    /// Attention output projection weight, `[d, d]`.
    pub(crate) const OUT_W: &str = "out.w";
    /// Attention output projection bias.
    pub(crate) const OUT_B: &str = "out.b";
    /// Post-attention layer norm weight (`LN(x + attn(x))`).
    pub(crate) const ATTN_LN_W: &str = "attn_ln.w";
    /// Post-attention layer norm bias.
    pub(crate) const ATTN_LN_B: &str = "attn_ln.b";
    /// First MLP projection weight, `[ffn, d]`.
    pub(crate) const FC1_W: &str = "fc1.w";
    /// First MLP projection bias.
    pub(crate) const FC1_B: &str = "fc1.b";
    /// Second MLP projection weight, `[d, ffn]`.
    pub(crate) const FC2_W: &str = "fc2.w";
    /// Second MLP projection bias.
    pub(crate) const FC2_B: &str = "fc2.b";
    /// Post-MLP layer norm weight (`LN(x + mlp(x))`).
    pub(crate) const MLP_LN_W: &str = "mlp_ln.w";
    /// Post-MLP layer norm bias.
    pub(crate) const MLP_LN_B: &str = "mlp_ln.b";
    /// DeBERTa-v2, **derived at load, never stored**: this layer's query projection of the
    /// normalised relative embeddings, `[2·span, d]` (`query_proj(LayerNorm(rel_embeddings))`).
    pub(crate) const POS_Q: &str = "pos_q";
    /// DeBERTa-v2, derived at load: the key projection of the same rows, `[2·span, d]`.
    pub(crate) const POS_K: &str = "pos_k";
}

/// Word embeddings, `[vocab, d]`.
pub(crate) const EMB_WORD: &str = "emb.word";
/// Position embeddings, `[max_position_embeddings, d]`.
pub(crate) const EMB_POS: &str = "emb.pos";
/// Token type embeddings, `[type_vocab, d]` (absent for DistilBERT).
pub(crate) const EMB_TYPE: &str = "emb.type";
/// Embedding layer norm weight.
pub(crate) const EMB_LN_W: &str = "emb.ln.w";
/// Embedding layer norm bias.
pub(crate) const EMB_LN_B: &str = "emb.ln.b";
/// Classifier pooling dense weight, `[d, d]` (BERT pooler, RoBERTa `classifier.dense`,
/// DistilBERT `pre_classifier`).
pub(crate) const HEAD_POOL_W: &str = "head.pool.w";
/// Classifier pooling dense bias.
pub(crate) const HEAD_POOL_B: &str = "head.pool.b";
/// Classifier weight, `[labels, d]`.
pub(crate) const HEAD_CLS_W: &str = "head.cls.w";
/// Classifier bias.
pub(crate) const HEAD_CLS_B: &str = "head.cls.b";

/// MPNet's relative attention bias, **transposed** against the checkpoint to `[heads][buckets]`
/// (the `nattn_flash_relbias_h64` table; `relative_attention_bias.weight` is `[buckets, heads]`).
pub(crate) const REL_BIAS: &str = "rel.bias";
/// DeBERTa-v2's relative embeddings, `[2·span, d]` (`encoder.rel_embeddings`).
pub(crate) const REL_EMB: &str = "rel.emb";
/// The relative embeddings' layer norm weight (`encoder.LayerNorm`, `norm_rel_ebd = layer_norm`).
pub(crate) const REL_LN_W: &str = "rel.ln.w";
/// Its bias.
pub(crate) const REL_LN_B: &str = "rel.ln.b";

/// Names of GLiNER's span head ([`Head::Span`]), each `Linear` as `<stage>.<k>.{w,b}` with `k`
/// the index of the layer in `create_projection_layer`'s two (`0` before the ReLU, `1` after).
pub mod span {
    /// The BiLSTM's tensors of one direction, PyTorch's layout: `w_ih` `[4H, d]`, `w_hh`
    /// `[4H, H]`, `b_ih` and `b_hh` `[4H]`, gates `i, f, g, o`.
    #[must_use]
    pub(crate) fn lstm(reverse: bool, part: &str) -> String {
        let dir = if reverse { "rev" } else { "fwd" };
        format!("span.lstm.{dir}.{part}")
    }
    /// The parts of one LSTM direction.
    pub(crate) const LSTM_PARTS: [&str; 4] = ["w_ih", "w_hh", "b_ih", "b_hh"];
    /// `span_rep_layer.project_start`: `d -> 4d -> d`.
    pub(crate) const START: &str = "span.start";
    /// `span_rep_layer.project_end`: `d -> 4d -> d`.
    pub(crate) const END: &str = "span.end";
    /// `span_rep_layer.out_project`: `2d -> 4d -> d`, over `relu([start ‖ end])`.
    pub(crate) const OUT: &str = "span.out";
    /// `prompt_rep_layer`: `d -> 4d -> d`.
    pub(crate) const PROMPT: &str = "span.prompt";
    /// The four projections, in export order.
    pub(crate) const PROJECTIONS: [&str; 4] = [START, END, OUT, PROMPT];

    /// The weight of layer `k` of projection `stage`, `[out, in]`.
    #[must_use]
    pub(crate) fn w(stage: &str, k: usize) -> String {
        format!("{stage}.{k}.w")
    }

    /// The bias of layer `k` of projection `stage`, `[out]`.
    #[must_use]
    pub(crate) fn b(stage: &str, k: usize) -> String {
        format!("{stage}.{k}.b")
    }
}

/// The span head's tensors and shapes at model width `d` (hidden width `d / 2` per LSTM
/// direction, projections `4d` wide inside).
#[must_use]
pub(crate) fn span_shapes(d: usize) -> Vec<(String, Vec<usize>)> {
    let h = d / 2;
    let mut out = Vec::new();
    for reverse in [false, true] {
        for (part, shape) in
            span::LSTM_PARTS
                .iter()
                .zip([vec![4 * h, d], vec![4 * h, h], vec![4 * h], vec![4 * h]])
        {
            out.push((span::lstm(reverse, part), shape));
        }
    }
    for stage in span::PROJECTIONS {
        let input = if stage == span::OUT { 2 * d } else { d };
        out.push((span::w(stage, 0), vec![4 * d, input]));
        out.push((span::b(stage, 0), vec![4 * d]));
        out.push((span::w(stage, 1), vec![d, 4 * d]));
        out.push((span::b(stage, 1), vec![d]));
    }
    out
}

/// The name of a per-layer tensor.
#[must_use]
pub(crate) fn layer(index: usize, part: &str) -> String {
    format!("layer.{index}.{part}")
}

/// The weight of the `k`-th sentence-transformers `Dense` layer, `[out, in]`.
#[must_use]
pub(crate) fn dense_w(k: usize) -> String {
    format!("head.dense.{k}.w")
}

/// The bias of the `k`-th sentence-transformers `Dense` layer, `[out]`.
#[must_use]
pub(crate) fn dense_b(k: usize) -> String {
    format!("head.dense.{k}.b")
}

/// Every stored tensor of a model, with its shape, in a fixed order.
#[must_use]
pub(crate) fn tensor_shapes(
    family: Family,
    dims: &Dims,
    head: &Head,
    relative: Option<&Relative>,
) -> Vec<(String, Vec<usize>)> {
    use part::*;
    let (d, ffn) = (dims.hidden_size, dims.intermediate_size);
    let mut out: Vec<(String, Vec<usize>)> = vec![(EMB_WORD.into(), vec![dims.vocab_size, d])];
    if family.has_position_table() {
        out.push((EMB_POS.into(), vec![dims.max_position_embeddings, d]));
    }
    if family.has_token_types() {
        out.push((EMB_TYPE.into(), vec![dims.type_vocab_size, d]));
    }
    out.push((EMB_LN_W.into(), vec![d]));
    out.push((EMB_LN_B.into(), vec![d]));
    for i in 0..dims.num_layers {
        for (p, shape) in [
            (QKV_W, vec![3 * d, d]),
            (QKV_B, vec![3 * d]),
            (OUT_W, vec![d, d]),
            (OUT_B, vec![d]),
            (ATTN_LN_W, vec![d]),
            (ATTN_LN_B, vec![d]),
            (FC1_W, vec![ffn, d]),
            (FC1_B, vec![ffn]),
            (FC2_W, vec![d, ffn]),
            (FC2_B, vec![d]),
            (MLP_LN_W, vec![d]),
            (MLP_LN_B, vec![d]),
        ] {
            out.push((layer(i, p), shape));
        }
    }
    match relative {
        Some(Relative::Buckets { buckets, .. }) => {
            out.push((REL_BIAS.into(), vec![dims.num_heads, *buckets]));
        }
        Some(r @ Relative::Disentangled { .. }) => {
            out.push((REL_EMB.into(), vec![r.rel_rows(), d]));
            out.push((REL_LN_W.into(), vec![d]));
            out.push((REL_LN_B.into(), vec![d]));
        }
        None => {}
    }
    match head {
        // A backbone's head is someone else's: no tensors here.
        Head::Tokens => {}
        Head::Span { .. } => out.extend(span_shapes(d)),
        Head::Classify { labels, .. } => {
            out.push((HEAD_POOL_W.into(), vec![d, d]));
            out.push((HEAD_POOL_B.into(), vec![d]));
            out.push((HEAD_CLS_W.into(), vec![labels.len(), d]));
            out.push((HEAD_CLS_B.into(), vec![labels.len()]));
        }
        // An audio head's shapes are [`wav2vec2_shapes`]'.
        Head::MeanClassify { .. } | Head::Ctc { .. } => {}
        Head::Embed { dense, .. } => {
            for (k, l) in dense.iter().enumerate() {
                out.push((dense_w(k), vec![l.out_features, l.in_features]));
                if l.bias {
                    out.push((dense_b(k), vec![l.out_features]));
                }
            }
        }
    }
    out
}

/// Names of wav2vec2's front-end tensors (the layers use [`part`], the head `HEAD_POOL_W` for
/// the projector and `HEAD_CLS_W` for the classifier).
pub mod w2v {
    /// Feature convolution `i`'s weight, tap-major `[c_out, k · c_in]`, no bias.
    #[must_use]
    pub fn conv_w(i: usize) -> String {
        format!("fe.conv.{i}.w")
    }
    /// The first convolution's group norm weight, `[c_0]`.
    pub(crate) const CONV_NORM_W: &str = "fe.norm.w";
    /// The first convolution's group norm bias.
    pub(crate) const CONV_NORM_B: &str = "fe.norm.b";
    /// Feature projection layer norm weight, `[c_last]`.
    pub(crate) const PROJ_LN_W: &str = "fp.ln.w";
    /// Feature projection layer norm bias.
    pub(crate) const PROJ_LN_B: &str = "fp.ln.b";
    /// Feature projection weight, `[d, c_last]`.
    pub(crate) const PROJ_W: &str = "fp.proj.w";
    /// Feature projection bias, `[d]`.
    pub(crate) const PROJ_B: &str = "fp.proj.b";
    /// Positional convolution weight, weight norm folded, tap-major per group `[d, k · d / g]`.
    pub const POS_CONV_W: &str = "pos.conv.w";
    /// Positional convolution bias, `[d]`.
    pub(crate) const POS_CONV_B: &str = "pos.conv.b";
    /// The encoder's layer norm after the positions are added, `[d]`.
    pub(crate) const ENC_LN_W: &str = "enc.ln.w";
    /// Its bias.
    pub(crate) const ENC_LN_B: &str = "enc.ln.b";
}

/// Every tensor of a wav2vec2 classifier, with its shape, in a fixed order.
#[must_use]
pub(crate) fn wav2vec2_shapes(
    dims: &Dims,
    audio: &AudioDims,
    head: &Head,
) -> Vec<(String, Vec<usize>)> {
    let d = dims.hidden_size;
    let mut out = Vec::new();
    let mut c_in = 1;
    for (i, c) in audio.conv.iter().enumerate() {
        out.push((w2v::conv_w(i), vec![c.channels, c.kernel * c_in]));
        c_in = c.channels;
    }
    let c0 = audio.conv.first().map_or(0, |c| c.channels);
    let cg = d / audio.pos_conv_groups.max(1);
    for (name, shape) in [
        (w2v::CONV_NORM_W, vec![c0]),
        (w2v::CONV_NORM_B, vec![c0]),
        (w2v::PROJ_LN_W, vec![c_in]),
        (w2v::PROJ_LN_B, vec![c_in]),
        (w2v::PROJ_W, vec![d, c_in]),
        (w2v::PROJ_B, vec![d]),
        (w2v::POS_CONV_W, vec![d, audio.pos_conv_kernel * cg]),
        (w2v::POS_CONV_B, vec![d]),
        (w2v::ENC_LN_W, vec![d]),
        (w2v::ENC_LN_B, vec![d]),
    ] {
        out.push((name.to_string(), shape));
    }
    out.extend(
        tensor_shapes(Family::Wav2vec2, dims, head, None)
            .into_iter()
            .filter(|(n, _)| n.starts_with("layer.")),
    );
    match head {
        Head::MeanClassify { proj, labels, .. } => {
            out.push((HEAD_POOL_W.into(), vec![*proj, d]));
            out.push((HEAD_POOL_B.into(), vec![*proj]));
            out.push((HEAD_CLS_W.into(), vec![labels.len(), *proj]));
            out.push((HEAD_CLS_B.into(), vec![labels.len()]));
        }
        Head::Ctc { vocab, .. } => {
            out.push((HEAD_CLS_W.into(), vec![vocab.len(), d]));
            out.push((HEAD_CLS_B.into(), vec![vocab.len()]));
        }
        // The text heads never sit on a wav2vec2 front end (`Manifest::validate`).
        Head::Classify { .. } | Head::Tokens | Head::Span { .. } | Head::Embed { .. } => {}
    }
    out
}

/// Every tensor a manifest's model stores: [`wav2vec2_shapes`] for an audio model, else
/// [`tensor_shapes`].
#[must_use]
pub(crate) fn manifest_shapes(manifest: &Manifest) -> Vec<(String, Vec<usize>)> {
    match &manifest.audio {
        Some(audio) => wav2vec2_shapes(&manifest.dims, audio, &manifest.head),
        None => tensor_shapes(
            manifest.family,
            &manifest.dims,
            &manifest.head,
            manifest.relative.as_ref(),
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::head::{Activation, PoolerActivation};

    #[test]
    fn distilbert_has_no_token_type_table_and_qkv_is_fused() {
        let dims = Dims {
            hidden_size: 8,
            num_layers: 1,
            num_heads: 2,
            intermediate_size: 16,
            vocab_size: 10,
            max_position_embeddings: 12,
            type_vocab_size: 0,
            layer_norm_eps: 1e-12,
            pad_token_id: 0,
        };
        let head = Head::Classify {
            pooler: PoolerActivation::Relu,
            labels: vec!["a".into(), "b".into()],
            activation: Activation::Softmax,
        };
        let shapes = tensor_shapes(Family::Distilbert, &dims, &head, None);
        assert!(shapes.iter().all(|(n, _)| n != EMB_TYPE));
        assert!(shapes.contains(&(layer(0, part::QKV_W), vec![24, 8])));
        assert!(shapes.contains(&(HEAD_CLS_W.to_string(), vec![2, 8])));
    }
}
