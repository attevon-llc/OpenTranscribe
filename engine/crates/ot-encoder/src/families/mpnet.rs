//! MPNet on the device (all-mpnet-base-v2, plan section 3.1 row 14; RF-E3).
//!
//! `modeling_mpnet.py` is the BERT block (`families::block`) with two differences:
//!
//! - **Embeddings:** word + position, no token types, positions as RoBERTa's
//!   (`create_position_ids_from_input_ids` with `MPNetEmbeddings.padding_idx = 1`, hard-coded:
//!   the exporter refuses another pad id).
//! - **Attention:** every layer adds the same relative position bias to its scaled scores
//!   (`MPNetEncoder.compute_position_bias`: `relative_position_bucket(key - query)` with 32
//!   buckets and maximum distance 128 over the plain positions `0..seq`, padding included, then
//!   `relative_attention_bias` per head). `nattn_flash_relbias_h64` buckets in-kernel and reads
//!   the table transposed, `[heads][32]` in FP32 ([`crate::layout::REL_BIAS`]).
//!
//! The pooling and `Normalize` of the sentence-transformers model are the shared heads.

use ot_nn::reference::attn::LenAttention;

use super::block::{self, Embedding};
use crate::config::{Family, Relative};
use crate::graph::PassKey;
use crate::heads::device as head;
use crate::layout;
use crate::manifest::Manifest;
use crate::program::Op;

/// The only head width `nattn_flash_relbias_h64` takes.
pub const HEAD_DIM: usize = 64;

/// Why `manifest` cannot run on the device, if it cannot.
///
/// # Errors
///
/// A message naming the first limit: the shared widths, heads other than 64, a relative
/// setting other than MPNet's 32 buckets to distance 128, or the head's.
pub fn support(manifest: &Manifest) -> Result<(), String> {
    block::support_widths(manifest)?;
    let head_dim = manifest.dims.head_dim();
    if head_dim != HEAD_DIM {
        return Err(format!(
            "heads of {head_dim} (the relative-bias kernel takes 64)"
        ));
    }
    if manifest.relative != Some(Relative::MPNET) {
        return Err(format!(
            "relative attention {:?} (the kernel buckets 32 to distance 128)",
            manifest.relative
        ));
    }
    head::support(manifest)
}

/// The encoder operations of `manifest` at `key`; any head width runs on the host emulation.
///
/// # Errors
///
/// A model that is not an MPNet.
pub fn encoder(manifest: &Manifest, key: PassKey) -> Result<Vec<Op>, String> {
    if manifest.family != Family::Mpnet {
        return Err(format!("{:?} is not an MPNet", manifest.family));
    }
    let dims = &manifest.dims;
    let pad = i32::try_from(dims.pad_token_id).unwrap_or(i32::MAX);
    let embedding = Embedding {
        pos_offset: pad.saturating_add(1),
        pad_position: Some(pad),
    };
    let (d, head_dim) = (dims.hidden_size, dims.head_dim());
    let scale = LenAttention::default_scale(head_dim);
    let attention = |_k: usize, qkv, out| {
        vec![Op::RelBiasAttention {
            qkv,
            out,
            d,
            head_dim,
            scale,
            table: layout::REL_BIAS.into(),
        }]
    };
    let mut ops = Vec::from(block::embed(manifest, key, embedding));
    ops.extend(block::layers(manifest, key, &attention));
    Ok(ops)
}
