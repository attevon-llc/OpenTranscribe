//! The BERT family on the device: BERT, RoBERTa/XLM-R and DistilBERT (plan section 7.3, RF-E2).
//!
//! The pass mirrors the host reference ([`crate::reference::bert::HostEncoder`]) operation for
//! operation (`families::block`), with `nattn_flash_lens_h64` / `_h32` as the attention. The head
//! follows ([`crate::heads::device`]).
//!
//! Families differ only in the embedding call (BERT: positions from 0, token types;
//! RoBERTa/XLM-R: positions from `pad + 1`, padding at `pad`, `modeling_xlm_roberta.py`
//! `create_position_ids_from_input_ids`; DistilBERT: no token types), as in the reference.

use ot_nn::reference::attn::LenAttention;

use super::block::{self, Embedding};
use crate::config::Family;
use crate::graph::PassKey;
use crate::heads::device as head;
use crate::manifest::Manifest;
use crate::program::Op;

/// Head widths the length-masked attention kernels exist for.
pub const HEAD_DIMS: [usize; 2] = [64, 32];

/// Why `manifest` cannot run on the device, if it cannot: the kernels' limits (even width of at
/// most `MAX_D`, heads of 64 or 32) and the head's ([`head::support`]).
///
/// # Errors
///
/// A message naming the first limit the model exceeds.
pub fn support(manifest: &Manifest) -> Result<(), String> {
    block::support_widths(manifest)?;
    let head_dim = manifest.dims.head_dim();
    if !HEAD_DIMS.contains(&head_dim) {
        return Err(format!("heads of {head_dim} (the kernels take 64 or 32)"));
    }
    head::support(manifest)
}

/// The encoder operations of `manifest` at `key`. The program itself takes any width (the host
/// emulation runs the tiny test models); [`support`] is the device's check.
///
/// # Errors
///
/// A family that is not a BERT-family one.
pub fn encoder(manifest: &Manifest, key: PassKey) -> Result<Vec<Op>, String> {
    let dims = &manifest.dims;
    let embedding = match manifest.family {
        Family::Roberta => {
            let pad = i32::try_from(dims.pad_token_id).unwrap_or(i32::MAX);
            Embedding {
                pos_offset: pad.saturating_add(1),
                pad_position: Some(pad),
            }
        }
        Family::Bert | Family::Distilbert => Embedding {
            pos_offset: 0,
            pad_position: None,
        },
        other => return Err(format!("{other:?} is not a BERT-family model")),
    };
    let (d, head_dim) = (dims.hidden_size, dims.head_dim());
    let attention = |_k: usize, qkv, out| {
        vec![Op::Attention {
            qkv,
            out,
            d,
            head_dim,
            scale: LenAttention::default_scale(head_dim),
        }]
    };
    let mut ops = Vec::from(block::embed(manifest, key, embedding));
    ops.extend(block::layers(manifest, key, &attention));
    Ok(ops)
}
