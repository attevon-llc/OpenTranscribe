//! The exported tensor layout: one name and one shape per tensor, the only place they are
//! spelled.
//!
//! The exporter writes these tensors, the loader checks a file against them, and the host
//! reference and the device runtime read them by these names. Matrices are row-major
//! `[outputs, inputs]`, as PyTorch's `nn.Linear` stores them and as cuBLASLt's
//! `Matmul::linear` reads its `b` operand (cudakit guide section 5).
//!
//! Two layout changes against the checkpoint:
//!
//! - **Fused projections.** Self-attention's Q, K and V are one `[3d, d]` matrix with a `[3d]`
//!   bias whose K third is zero (Whisper's `k_proj` has no bias), so one GEMM produces all three;
//!   cross-attention's K and V are one `[2d, d]` matrix, the `wenc_xkv_pack` GEMM.
//! - **Convolutions in im2col order, tap-major.** `conv.w[o][k * c_in + c] = weight[o][c][k]`,
//!   so `wenc_im2col1/2` write the three taps of a frame as three contiguous runs of channels and
//!   the convolution is one GEMM against `[frames, 3 * c_in]`.

use safetensors::Dtype;

use crate::manifest::{Dims, WeightDtype};

/// Names of the per-layer tensors under `enc.<i>.` (encoder) or `dec.<i>.` (decoder).
pub mod part {
    /// Pre-attention layer norm weight.
    pub(crate) const ATTN_LN_W: &str = "attn_ln.w";
    /// Pre-attention layer norm bias.
    pub(crate) const ATTN_LN_B: &str = "attn_ln.b";
    /// Fused self-attention projection, `[3d, d]`.
    pub const QKV_W: &str = "qkv.w";
    /// Fused self-attention bias, `[3d]`, zero in the K third.
    pub(crate) const QKV_B: &str = "qkv.b";
    /// Self-attention output projection weight.
    pub const OUT_W: &str = "out.w";
    /// Self-attention output projection bias.
    pub(crate) const OUT_B: &str = "out.b";
    /// Pre-cross-attention layer norm weight (decoder).
    pub(crate) const XATTN_LN_W: &str = "xattn_ln.w";
    /// Pre-cross-attention layer norm bias (decoder).
    pub(crate) const XATTN_LN_B: &str = "xattn_ln.b";
    /// Cross-attention query projection weight (decoder).
    pub(crate) const XQ_W: &str = "xq.w";
    /// Cross-attention query projection bias (decoder).
    pub(crate) const XQ_B: &str = "xq.b";
    /// Fused cross-attention K and V projection, `[2d, d]` (decoder).
    pub const XKV_W: &str = "xkv.w";
    /// Fused cross-attention bias, `[2d]`, zero in the K half (decoder).
    pub const XKV_B: &str = "xkv.b";
    /// Cross-attention output projection weight (decoder).
    pub(crate) const XOUT_W: &str = "xout.w";
    /// Cross-attention output projection bias (decoder).
    pub(crate) const XOUT_B: &str = "xout.b";
    /// Pre-MLP layer norm weight.
    pub(crate) const MLP_LN_W: &str = "mlp_ln.w";
    /// Pre-MLP layer norm bias.
    pub(crate) const MLP_LN_B: &str = "mlp_ln.b";
    /// First MLP projection weight, `[ffn, d]`.
    pub const FC1_W: &str = "fc1.w";
    /// First MLP projection bias.
    pub(crate) const FC1_B: &str = "fc1.b";
    /// Second MLP projection weight, `[d, ffn]`.
    pub const FC2_W: &str = "fc2.w";
    /// Second MLP projection bias.
    pub(crate) const FC2_B: &str = "fc2.b";
}

/// conv1 weight, `[d, 3 * n_mels]` tap-major.
pub const CONV1_W: &str = "enc.conv1.w";
/// conv1 bias.
pub const CONV1_B: &str = "enc.conv1.b";
/// conv2 weight, `[d, 3 * d]` tap-major.
pub const CONV2_W: &str = "enc.conv2.w";
/// conv2 bias.
pub const CONV2_B: &str = "enc.conv2.b";
/// Encoder positions, `[max_source_positions, d]`.
pub(crate) const ENC_POS: &str = "enc.pos";
/// Final encoder layer norm weight.
pub const ENC_LN_W: &str = "enc.ln.w";
/// Final encoder layer norm bias.
pub const ENC_LN_B: &str = "enc.ln.b";
/// Token embedding, `[vocab, d]`, also the output projection (tied).
pub const DEC_EMBED: &str = "dec.embed";
/// Decoder positions, `[max_target_positions, d]`.
pub(crate) const DEC_POS: &str = "dec.pos";
/// Final decoder layer norm weight.
pub(crate) const DEC_LN_W: &str = "dec.ln.w";
/// Final decoder layer norm bias.
pub(crate) const DEC_LN_B: &str = "dec.ln.b";

/// The name of a per-layer encoder tensor.
#[must_use]
pub fn enc(layer: usize, part: &str) -> String {
    format!("enc.{layer}.{part}")
}

/// The name of a per-layer decoder tensor.
#[must_use]
pub(crate) fn dec(layer: usize, part: &str) -> String {
    format!("dec.{layer}.{part}")
}

/// Every tensor of a model with `dims`, with its shape, in a fixed order.
#[must_use]
pub fn tensor_shapes(dims: &Dims) -> Vec<(String, Vec<usize>)> {
    use part::*;
    let d = dims.d_model;
    let mut out: Vec<(String, Vec<usize>)> = vec![
        (CONV1_W.into(), vec![d, 3 * dims.num_mel_bins]),
        (CONV1_B.into(), vec![d]),
        (CONV2_W.into(), vec![d, 3 * d]),
        (CONV2_B.into(), vec![d]),
        (ENC_POS.into(), vec![dims.max_source_positions, d]),
    ];
    let block = |ffn: usize, cross: bool| {
        let mut parts: Vec<(&str, Vec<usize>)> = vec![
            (ATTN_LN_W, vec![d]),
            (ATTN_LN_B, vec![d]),
            (QKV_W, vec![3 * d, d]),
            (QKV_B, vec![3 * d]),
            (OUT_W, vec![d, d]),
            (OUT_B, vec![d]),
        ];
        if cross {
            parts.extend([
                (XATTN_LN_W, vec![d]),
                (XATTN_LN_B, vec![d]),
                (XQ_W, vec![d, d]),
                (XQ_B, vec![d]),
                (XKV_W, vec![2 * d, d]),
                (XKV_B, vec![2 * d]),
                (XOUT_W, vec![d, d]),
                (XOUT_B, vec![d]),
            ]);
        }
        parts.extend([
            (MLP_LN_W, vec![d]),
            (MLP_LN_B, vec![d]),
            (FC1_W, vec![ffn, d]),
            (FC1_B, vec![ffn]),
            (FC2_W, vec![d, ffn]),
            (FC2_B, vec![d]),
        ]);
        parts
    };
    for layer in 0..dims.encoder_layers {
        for (p, shape) in block(dims.encoder_ffn_dim, false) {
            out.push((enc(layer, p), shape));
        }
    }
    out.push((ENC_LN_W.into(), vec![d]));
    out.push((ENC_LN_B.into(), vec![d]));
    out.push((DEC_EMBED.into(), vec![dims.vocab_size, d]));
    out.push((DEC_POS.into(), vec![dims.max_target_positions, d]));
    for layer in 0..dims.decoder_layers {
        for (p, shape) in block(dims.decoder_ffn_dim, true) {
            out.push((dec(layer, p), shape));
        }
    }
    out.push((DEC_LN_W.into(), vec![d]));
    out.push((DEC_LN_B.into(), vec![d]));
    out
}

/// The weights an INT8 export stores as INT8: every encoder layer's fused QKV, output
/// projection, fc1 and fc2. The convolutions, the decoder and
/// the cross K/V projection stay FP16.
#[must_use]
pub(crate) fn int8_products(dims: &Dims) -> Vec<String> {
    (0..dims.encoder_layers)
        .flat_map(|layer| {
            [part::QKV_W, part::OUT_W, part::FC1_W, part::FC2_W].map(|p| enc(layer, p))
        })
        .collect()
}

/// The per-output-row FP32 scale stored beside the INT8 weight `weight` (`enc.0.fc1.w` →
/// `enc.0.fc1.qscale`).
#[must_use]
pub(crate) fn qscale(weight: &str) -> String {
    format!("{}.qscale", weight.strip_suffix(".w").unwrap_or(weight))
}

/// Every tensor an export of storage type `dtype` holds, with its shape and stored type: the
/// [`tensor_shapes`] in that type, except in an INT8 export, where each of the
/// `int8_products` is `I8` and is followed by its `qscale`, `F32` `[outputs]`.
#[must_use]
pub fn stored_tensors(dims: &Dims, dtype: WeightDtype) -> Vec<(String, Vec<usize>, Dtype)> {
    let int8 = int8_products(dims);
    let mut out = Vec::new();
    for (name, shape) in tensor_shapes(dims) {
        match dtype {
            WeightDtype::F32 => out.push((name, shape, Dtype::F32)),
            WeightDtype::F16 => out.push((name, shape, Dtype::F16)),
            WeightDtype::I8 if int8.contains(&name) => {
                let scale = (qscale(&name), vec![shape[0]], Dtype::F32);
                out.push((name, shape, Dtype::I8));
                out.push(scale);
            }
            WeightDtype::I8 => out.push((name, shape, Dtype::F16)),
        }
    }
    out
}

/// A PyTorch `[out, c_in, k]` convolution weight in the tap-major order of its im2col operand,
/// `[out, k · c_in]`: `out[o][j · c_in + c] = weight[o][c][j]`.
///
/// The one copy of this permutation in the workspace: Whisper's two `k = 3` convolutions, and
/// `ot-encoder`'s wav2vec2 feature encoder (`k` 10, 3, 2) and grouped positional convolution
/// (`k` 128 over a group's `c_in` channels) use it, so the im2col kernels (`wenc_im2col*`,
/// `nconv_im2col1d`, `nconv_grouped`) read every weight the same way.
#[must_use]
pub fn conv_tap_major(weight: &[f32], outputs: usize, inputs: usize, k: usize) -> Vec<f32> {
    let mut out = vec![0.0; weight.len()];
    for o in 0..outputs {
        for c in 0..inputs {
            for j in 0..k {
                out[(o * k + j) * inputs + c] = weight[(o * inputs + c) * k + j];
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conv_weights_are_tap_major() {
        // two outputs, two input channels: weight[o][c][k] = 100 o + 10 c + k
        let weight: Vec<f32> = (0..2)
            .flat_map(|o| {
                (0..2).flat_map(move |c| (0..3).map(move |k| (100 * o + 10 * c + k) as f32))
            })
            .collect();
        let tap = conv_tap_major(&weight, 2, 2, 3);
        assert_eq!(&tap[..6], &[0.0, 10.0, 1.0, 11.0, 2.0, 12.0]);
        assert_eq!(&tap[6..], &[100.0, 110.0, 101.0, 111.0, 102.0, 112.0]);
    }

    #[test]
    fn any_kernel_width_is_tap_major() {
        // one output, three input channels, k = 2 (wav2vec2's last feature convolutions):
        // weight[0][c][j] = 10 c + j
        let weight: Vec<f32> = (0..3)
            .flat_map(|c| (0..2).map(move |j| (10 * c + j) as f32))
            .collect();
        assert_eq!(
            conv_tap_major(&weight, 1, 3, 2),
            [0.0, 10.0, 20.0, 1.0, 11.0, 21.0]
        );
        // a single input channel (wav2vec2's first convolution) is the identity
        let taps: Vec<f32> = (0..10).map(|j| j as f32).collect();
        assert_eq!(conv_tap_major(&taps, 1, 1, 10), taps);
    }
}
