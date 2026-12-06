//! The exported tensor layout: one name and one shape per tensor, the only place they are spelled.
//!
//! The exporter writes these tensors, the loader checks a file against them, and the reference
//! and the backends read them by these names. Matrices are row-major `[outputs, inputs]`, as
//! PyTorch's `nn.Linear` stores them and as cuBLASLt's `Matmul::linear` reads its `b` operand
//! (cudakit guide section 5), the convention of `ot_whisper::layout`.
//!
//! One change against the checkpoint: self-attention's Q, K and V are one `[3d, d]` matrix with a
//! `[3d]` bias, rows `[Q; K; V]`, so one GEMM produces all three and the flash kernels read the
//! fused output (plan section 11.3). Every family maps to the same names; the head tensors depend
//! on the [`Head`].

use crate::config::{Dims, Family};
use crate::head::Head;

/// Names of the per-layer tensors under `layer.<i>.`.
pub mod part {
    /// Fused self-attention projection, `[3d, d]`, rows Q then K then V.
    pub const QKV_W: &str = "qkv.w";
    /// Fused self-attention bias, `[3d]`.
    pub const QKV_B: &str = "qkv.b";
    /// Attention output projection weight, `[d, d]`.
    pub const OUT_W: &str = "out.w";
    /// Attention output projection bias.
    pub const OUT_B: &str = "out.b";
    /// Post-attention layer norm weight (`LN(x + attn(x))`).
    pub const ATTN_LN_W: &str = "attn_ln.w";
    /// Post-attention layer norm bias.
    pub const ATTN_LN_B: &str = "attn_ln.b";
    /// First MLP projection weight, `[ffn, d]`.
    pub const FC1_W: &str = "fc1.w";
    /// First MLP projection bias.
    pub const FC1_B: &str = "fc1.b";
    /// Second MLP projection weight, `[d, ffn]`.
    pub const FC2_W: &str = "fc2.w";
    /// Second MLP projection bias.
    pub const FC2_B: &str = "fc2.b";
    /// Post-MLP layer norm weight (`LN(x + mlp(x))`).
    pub const MLP_LN_W: &str = "mlp_ln.w";
    /// Post-MLP layer norm bias.
    pub const MLP_LN_B: &str = "mlp_ln.b";
}

/// Word embeddings, `[vocab, d]`.
pub const EMB_WORD: &str = "emb.word";
/// Position embeddings, `[max_position_embeddings, d]`.
pub const EMB_POS: &str = "emb.pos";
/// Token type embeddings, `[type_vocab, d]` (absent for DistilBERT).
pub const EMB_TYPE: &str = "emb.type";
/// Embedding layer norm weight.
pub const EMB_LN_W: &str = "emb.ln.w";
/// Embedding layer norm bias.
pub const EMB_LN_B: &str = "emb.ln.b";
/// Classifier pooling dense weight, `[d, d]` (BERT pooler, RoBERTa `classifier.dense`,
/// DistilBERT `pre_classifier`).
pub const HEAD_POOL_W: &str = "head.pool.w";
/// Classifier pooling dense bias.
pub const HEAD_POOL_B: &str = "head.pool.b";
/// Classifier weight, `[labels, d]`.
pub const HEAD_CLS_W: &str = "head.cls.w";
/// Classifier bias.
pub const HEAD_CLS_B: &str = "head.cls.b";

/// The name of a per-layer tensor.
#[must_use]
pub fn layer(index: usize, part: &str) -> String {
    format!("layer.{index}.{part}")
}

/// The weight of the `k`-th sentence-transformers `Dense` layer, `[out, in]`.
#[must_use]
pub fn dense_w(k: usize) -> String {
    format!("head.dense.{k}.w")
}

/// The bias of the `k`-th sentence-transformers `Dense` layer, `[out]`.
#[must_use]
pub fn dense_b(k: usize) -> String {
    format!("head.dense.{k}.b")
}

/// Every tensor of a model, with its shape, in a fixed order.
#[must_use]
pub fn tensor_shapes(family: Family, dims: &Dims, head: &Head) -> Vec<(String, Vec<usize>)> {
    use part::*;
    let (d, ffn) = (dims.hidden_size, dims.intermediate_size);
    let mut out: Vec<(String, Vec<usize>)> = vec![
        (EMB_WORD.into(), vec![dims.vocab_size, d]),
        (EMB_POS.into(), vec![dims.max_position_embeddings, d]),
    ];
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
    match head {
        Head::Classify { labels, .. } => {
            out.push((HEAD_POOL_W.into(), vec![d, d]));
            out.push((HEAD_POOL_B.into(), vec![d]));
            out.push((HEAD_CLS_W.into(), vec![labels.len(), d]));
            out.push((HEAD_CLS_B.into(), vec![labels.len()]));
        }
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
        let shapes = tensor_shapes(Family::Distilbert, &dims, &head);
        assert!(shapes.iter().all(|(n, _)| n != EMB_TYPE));
        assert!(shapes.contains(&(layer(0, part::QKV_W), vec![24, 8])));
        assert!(shapes.contains(&(HEAD_CLS_W.to_string(), vec![2, 8])));
    }
}
