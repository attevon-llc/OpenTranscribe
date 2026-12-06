// SPDX-License-Identifier: Apache-2.0
//! Fused self-attention with a per-item key length, for the sm_80 tier (plan section 3.2, area
//! `nattn`, rows marked K0).
//!
//! The algorithm is `wattn_enc_flash_f16`'s (`ot-whisper-kernels/src/wattn/flash.rs`, itself
//! mimizuku's `enc_flash`), with three changes a padded text batch needs:
//!
//! - item `g` attends to its first `lens[g]` keys only (clamped to `seq`); keys at or past the
//!   length are `-inf` exactly as Whisper's frames past the window are, and key tiles wholly past
//!   it are skipped. Every query row is computed, padded ones too, as `transformers` computes
//!   them under the same mask (`modeling_bert.py`, `eager_attention_forward` and SDPA with the
//!   extended attention mask). An item of length 0 writes zeros;
//! - the score scale is a parameter (`1 / sqrt(head_dim)` for every model here);
//! - the head width is 64 or 32, one entry each (`nattn_flash_lens_h64`, `_h32`): MiniLM and
//!   the multilingual MiniLM have 12 heads of 32.
//!
//! It reads Q, K and V from a fused QKV projection `[batch · seq, 3d]` and writes the merged
//! context `[batch · seq, d]`. FP32 scores from `mma.sync.m16n8k16`, an online softmax with
//! `expf`, probabilities rounded to FP16 for `P · V`, the output divided by the row sum and
//! rounded once. Grid `(ceil(seq / (16 · warps)), d / head_dim, batch)`, `32 · warps` threads,
//! dynamic shared memory [`shared_bytes`].
//!
//! The kernel needs `mma.sync` and `cp.async`, which cuda-oxide only emits for sm_80 and newer:
//! the sm_75 variant of this area traps, and the host never loads it (`ot_nn::kernels`).

#[cfg(feature = "tier-sm80")]
mod flash;

use cuda_device::{DisjointSlice, kernel};

/// Keys per tile of the online softmax.
pub const KEY_TILE: usize = 64;

/// Dynamic shared memory of a block of `warps` warps at head width `head_dim`, in bytes: its
/// `16 · warps` query rows and two double-buffered key and value tiles, rows of `head_dim + 8`
/// halves (16-byte aligned, and the eight rows one `ldmatrix` reads fall in distinct banks).
pub const fn shared_bytes(warps: usize, head_dim: usize) -> usize {
    (16 * warps + 4 * KEY_TILE) * (head_dim + 8) * 2
}

/// Length-masked fused attention at head width 64 over FP16 `qkv` `[batch · seq, 3d]` into FP16
/// `out` `[batch · seq, d]`; `d` is a multiple of 64.
#[kernel]
pub fn nattn_flash_lens_h64(
    qkv: &[u16],
    lens: &[u32],
    mut out: DisjointSlice<u16>,
    d: u32,
    seq: u32,
    scale: f32,
) {
    #[cfg(feature = "tier-sm80")]
    flash::run::<64>(qkv, lens, &mut out, d as usize, seq as usize, scale);
    #[cfg(not(feature = "tier-sm80"))]
    {
        let _ = (qkv, lens, &mut out, d, seq, scale);
        cuda_device::debug::trap();
    }
}

/// Length-masked fused attention at head width 32 over FP16 `qkv` `[batch · seq, 3d]` into FP16
/// `out` `[batch · seq, d]`; `d` is a multiple of 32.
#[kernel]
pub fn nattn_flash_lens_h32(
    qkv: &[u16],
    lens: &[u32],
    mut out: DisjointSlice<u16>,
    d: u32,
    seq: u32,
    scale: f32,
) {
    #[cfg(feature = "tier-sm80")]
    flash::run::<32>(qkv, lens, &mut out, d as usize, seq as usize, scale);
    #[cfg(not(feature = "tier-sm80"))]
    {
        let _ = (qkv, lens, &mut out, d, seq, scale);
        cuda_device::debug::trap();
    }
}
