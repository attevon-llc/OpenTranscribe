//! Device passes per model family (plan section 3.3, `src/families/`).
//!
//! - [`bert`]: BERT, RoBERTa/XLM-R and DistilBERT on the `nn` and Whisper kernels.
//! - [`mpnet`]: MPNet, the BERT block with `nattn_flash_relbias_h64` (RF-E3).
//! - [`deberta`]: DeBERTa-v2/v3, the BERT block with the unfused disentangled attention (RF-E3).
//! - [`wav2vec2`]: the gender model on the `nn` kernels, the reused Whisper areas and cuBLASLt
//!   products, judged against [`crate::reference::wav2vec2`] (`tests/device_wav2vec2.rs`).
//!
//! The token families write a [`crate::program::Program`] for a manifest and a pass shape
//! ([`program`]): one pass description each, sharing `block`'s layer; the head's operations
//! come from [`crate::heads::device`].

pub mod bert;
mod block;
pub mod deberta;
pub mod mpnet;
pub mod wav2vec2;

use crate::config::Family;
use crate::graph::PassKey;
use crate::heads::device as head;
use crate::manifest::Manifest;
use crate::program::{Precision, Program};

/// Why `manifest` cannot run on the CUDA device, if it cannot: its family's kernel limits.
///
/// # Errors
///
/// A message naming the first limit, or an audio family (it runs in [`wav2vec2`]).
pub fn support(manifest: &Manifest) -> Result<(), String> {
    match manifest.family {
        Family::Bert | Family::Roberta | Family::Distilbert => bert::support(manifest),
        Family::Mpnet => mpnet::support(manifest),
        Family::DebertaV2 => deberta::support(manifest),
        Family::Wav2vec2 => Err(AUDIO.into()),
    }
}

const AUDIO: &str = "wav2vec2 is not a token family: it runs in families::wav2vec2";

/// The pass of `manifest` at `key` in `precision` (which sizes DeBERTa's attention chunks): the
/// family's encoder, then the head. The program takes any width (the host emulation runs the
/// tiny test models); [`support`] is the device's check.
///
/// # Errors
///
/// [`head::support`]'s message when the head has no device operations, or an audio family.
pub fn program(manifest: &Manifest, key: PassKey, precision: Precision) -> Result<Program, String> {
    let mut ops = match manifest.family {
        Family::Bert | Family::Roberta | Family::Distilbert => bert::encoder(manifest, key)?,
        Family::Mpnet => mpnet::encoder(manifest, key)?,
        Family::DebertaV2 => deberta::encoder(manifest, key, precision)?,
        Family::Wav2vec2 => return Err(AUDIO.into()),
    };
    let readback = head::ops(manifest, key, &mut ops)?;
    Ok(Program { key, ops, readback })
}
