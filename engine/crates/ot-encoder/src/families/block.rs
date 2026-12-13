//! What every token family's pass shares (`BertLayer` and its kin): the width limits of the
//! kernels, the embedding call and the post-LN layer with the family's attention in the middle.
//!
//! | Reference | Device |
//! |---|---|
//! | embeddings, `LN` | `nembed_ln` into `X` |
//! | fused QKV | `X · qkvᵀ` into `Wide` (cuBLASLt, the bias filled first, then β = 1) |
//! | the family's attention | into `Mid` |
//! | output projection, `h = LN(x + ·)` | `Mid · outᵀ` into `Dx`; `wenc_add_layernorm(X, Dx)` leaves `h` in `Dx` |
//! | `gelu(fc1(h))` | `Dx · fc1ᵀ` into `Wide`, `wgelu_erf` |
//! | `fc2`, `LN(h + ·)` | `Wide · fc2ᵀ` into `X`; `wenc_add_layernorm(Dx, X)` leaves the layer output in `X` |
//!
//! So the layer output always ends in `X` and four FP16 buffers carry the whole pass, as
//! `ot-whisper`'s encoder (`cuda/encoder.rs`).

use ot_nn::kernels::embed::MAX_D;

use crate::graph::PassKey;
use crate::layout::{self, part};
use crate::manifest::Manifest;
use crate::program::{Buf, Gemm, Op, Region};

/// The kernels' width limits every token family shares: an even width of at most [`MAX_D`]
/// (`nembed_ln`, the layer norms) and an even MLP width.
///
/// # Errors
///
/// A message naming the first limit the model exceeds.
pub(super) fn support_widths(manifest: &Manifest) -> Result<(), String> {
    let d = manifest.dims.hidden_size;
    if d == 0 || !d.is_multiple_of(2) || d > MAX_D {
        return Err(format!("width {d} is not an even width up to {MAX_D}"));
    }
    if !manifest.dims.intermediate_size.is_multiple_of(2) {
        return Err("an odd MLP width".into());
    }
    Ok(())
}

/// `[tokens][d]` of `buf` in a pass of `key`.
pub(super) fn act(manifest: &Manifest, key: PassKey, buf: Buf) -> Region {
    Region::new(buf, key.tokens() * manifest.dims.hidden_size)
}

/// How a family's embedding call differs.
#[derive(Debug, Clone, Copy)]
pub(super) struct Embedding {
    /// Position of a row's first token.
    pub(super) pos_offset: i32,
    /// The position padded tokens take, `None` to keep counting.
    pub(super) pad_position: Option<i32>,
}

/// The embedding operation and its `emb` stage mark.
pub(super) fn embed(manifest: &Manifest, key: PassKey, e: Embedding) -> [Op; 2] {
    let family = manifest.family;
    let x = act(manifest, key, Buf::X);
    [
        Op::Embed {
            out: x,
            positions: family.has_position_table(),
            mask_padded: family == crate::config::Family::DebertaV2,
            pos_offset: e.pos_offset,
            pad_position: e.pad_position,
            eps: manifest.dims.layer_norm_eps as f32,
            token_types: family.has_token_types(),
        },
        Op::Mark {
            stage: "emb".into(),
            x,
        },
    ]
}

/// The attention of layer `k`: the fused `qkv` region in, `out` (`Mid`) written.
pub(super) type Attention<'a> = &'a dyn Fn(usize, Region, Region) -> Vec<Op>;

/// Every layer of the model: QKV, `attention`, output projection, norms, MLP, and the
/// `layer<k>` stage mark.
pub(super) fn layers(manifest: &Manifest, key: PassKey, attention: Attention<'_>) -> Vec<Op> {
    let dims = &manifest.dims;
    let (d, ffn, tokens) = (dims.hidden_size, dims.intermediate_size, key.tokens());
    let eps = dims.layer_norm_eps as f32;
    let act = |buf: Buf| act(manifest, key, buf);
    let linear = |x: Region, k: usize, name: (&str, &str), y: Region, outputs: usize| Op::Linear {
        gemm: Gemm {
            x,
            x_stride: None,
            w: layout::layer(k, name.0),
            b: Some(layout::layer(k, name.1)),
            y,
            rows: tokens,
            outputs,
            inputs: x.len / tokens.max(1),
        },
        relu: false,
    };
    let norm = |x: Buf, dx: Buf, k: usize, name: (&str, &str)| Op::AddLayerNorm {
        x: act(x),
        dx: act(dx),
        w: layout::layer(k, name.0),
        b: layout::layer(k, name.1),
        eps,
    };
    let qkv = Region::new(Buf::Wide, tokens * 3 * d);
    let hidden = Region::new(Buf::Wide, tokens * ffn);
    let mut ops = Vec::new();
    for k in 0..dims.num_layers {
        ops.push(linear(
            act(Buf::X),
            k,
            (part::QKV_W, part::QKV_B),
            qkv,
            3 * d,
        ));
        ops.extend(attention(k, qkv, act(Buf::Mid)));
        ops.extend([
            linear(
                act(Buf::Mid),
                k,
                (part::OUT_W, part::OUT_B),
                act(Buf::Dx),
                d,
            ),
            norm(Buf::X, Buf::Dx, k, (part::ATTN_LN_W, part::ATTN_LN_B)),
            linear(act(Buf::Dx), k, (part::FC1_W, part::FC1_B), hidden, ffn),
            Op::Gelu { x: hidden },
            linear(hidden, k, (part::FC2_W, part::FC2_B), act(Buf::X), d),
            norm(Buf::Dx, Buf::X, k, (part::MLP_LN_W, part::MLP_LN_B)),
            Op::Mark {
                stage: format!("layer{k}"),
                x: act(Buf::X),
            },
        ]);
    }
    ops
}
