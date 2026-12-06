//! The BERT family on the device: BERT, RoBERTa/XLM-R and DistilBERT (plan section 7.3, RF-E2).
//!
//! The pass mirrors the host reference ([`crate::reference::bert::HostEncoder`]) operation for
//! operation, with the kernels' FP16 rounding points:
//!
//! | Reference | Device |
//! |---|---|
//! | word (+ type) + position, `LN` | `nembed_ln` into `X` |
//! | fused QKV | `X · qkvᵀ` into `Wide` (`wenc_fill_bias` + cuBLASLt, `addmm`) |
//! | masked self-attention | `nattn_flash_lens_h64` / `_h32` into `Mid` |
//! | output projection, `h = LN(x + ·)` | `Mid · outᵀ` into `Dx`; `wenc_add_layernorm(X, Dx)` leaves `h` in `Dx` |
//! | `gelu(fc1(h))` | `Dx · fc1ᵀ` into `Wide`, `wgelu_erf` |
//! | `fc2`, `LN(h + ·)` | `Wide · fc2ᵀ` into `X`; `wenc_add_layernorm(Dx, X)` leaves the layer output in `X` |
//!
//! So the layer output always ends in `X` and four FP16 buffers carry the whole pass, as
//! `ot-whisper`'s encoder (`cuda/encoder.rs`). The head follows ([`crate::heads::device`]).
//!
//! Families differ only in the embedding call (BERT: positions from 0, token types;
//! RoBERTa/XLM-R: positions from `pad + 1`, padding at `pad`, `modeling_xlm_roberta.py`
//! `create_position_ids_from_input_ids`; DistilBERT: no token types), as in the reference.

use ot_nn::kernels::embed::MAX_D;
use ot_nn::reference::attn::LenAttention;

use crate::config::Family;
use crate::graph::PassKey;
use crate::heads::device as head;
use crate::layout::{self, part};
use crate::manifest::Manifest;
use crate::program::{Buf, Gemm, Op, Program, Region};

/// Head widths the length-masked attention kernels exist for.
pub const HEAD_DIMS: [usize; 2] = [64, 32];

/// Why `manifest` cannot run on the device, if it cannot: the kernels' limits (even width of at
/// most [`MAX_D`], heads of 64 or 32) and the head's ([`head::support`]).
///
/// # Errors
///
/// A message naming the first limit the model exceeds.
pub fn support(manifest: &Manifest) -> Result<(), String> {
    let d = manifest.dims.hidden_size;
    if d == 0 || !d.is_multiple_of(2) || d > MAX_D {
        return Err(format!("width {d} is not an even width up to {MAX_D}"));
    }
    let head_dim = manifest.dims.head_dim();
    if !HEAD_DIMS.contains(&head_dim) {
        return Err(format!("heads of {head_dim} (the kernels take 64 or 32)"));
    }
    if !manifest.dims.intermediate_size.is_multiple_of(2) {
        return Err("an odd MLP width".into());
    }
    head::support(manifest)
}

/// The pass of `manifest` at `key`: the encoder, then the head. The program itself takes any
/// width (the host emulation runs the tiny test models); [`support`] is the device's check.
///
/// # Errors
///
/// [`head::support`]'s message when the head has no device operations, or a family that is not
/// a token family (wav2vec2 runs in [`super::wav2vec2`]).
pub fn program(manifest: &Manifest, key: PassKey) -> Result<Program, String> {
    let mut ops = encoder(manifest, key)?;
    let readback = head::ops(manifest, key, &mut ops)?;
    Ok(Program { key, ops, readback })
}

fn encoder(manifest: &Manifest, key: PassKey) -> Result<Vec<Op>, String> {
    let dims = &manifest.dims;
    let (d, ffn, tokens) = (dims.hidden_size, dims.intermediate_size, key.tokens());
    let eps = dims.layer_norm_eps as f32;
    let act = |buf: Buf| Region::new(buf, tokens * d);
    let (pos_offset, pad_position) = match manifest.family {
        Family::Roberta => {
            let pad = i32::try_from(dims.pad_token_id).unwrap_or(i32::MAX);
            (pad.saturating_add(1), Some(pad))
        }
        Family::Bert | Family::Distilbert => (0, None),
        Family::Wav2vec2 => {
            return Err("wav2vec2 is not a token family: it runs in families::wav2vec2".into());
        }
    };
    let mut ops = vec![
        Op::Embed {
            out: act(Buf::X),
            pos_offset,
            pad_position,
            eps,
            token_types: manifest.family.has_token_types(),
        },
        Op::Mark {
            stage: "emb".into(),
            x: act(Buf::X),
        },
    ];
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
    for k in 0..dims.num_layers {
        ops.extend([
            linear(act(Buf::X), k, (part::QKV_W, part::QKV_B), qkv, 3 * d),
            Op::Attention {
                qkv,
                out: act(Buf::Mid),
                d,
                head_dim: dims.head_dim(),
                scale: LenAttention::default_scale(dims.head_dim()),
            },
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
    Ok(ops)
}
