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
//! `nattn_flash_relbias_h64` (lane RF-K1) is the width-64 kernel with MPNet's relative position
//! bias added to every scaled score in FP32 before the online softmax
//! (`modeling_mpnet.py`, `MPNetSelfAttention`: scores `/ sqrt(d)`, `+= position_bias`, then the
//! mask): `table[head][mpnet_bucket(query, key)]` from the `[heads][32]` FP32 table, the bucket
//! computed in-kernel ([`mpnet_bucket`]). Positions are `0..seq` as `compute_position_bias`
//! makes them, padding included.
//!
//! `nattn_deberta_rel` (lane RF-K1, [`deberta`]) is DeBERTa-v2's disentangled-attention
//! gather-add with the mask and the row softmax; it uses no `mma`, so it runs in both tiers,
//! though the host loads the area at sm_80 only.
//!
//! The kernel needs `mma.sync` and `cp.async`, which cuda-oxide only emits for sm_80 and newer:
//! the sm_75 variant of this area traps, and the host never loads it (`ot_nn::kernels`).

mod deberta;
#[cfg(feature = "tier-sm80")]
mod flash;

pub use deberta::MAX_SEQ;

use cuda_device::{DisjointSlice, SharedArray, kernel};

use crate::common::MAX_WARPS;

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
    flash::run::<64, _>(
        qkv,
        lens,
        flash::NoBias,
        &mut out,
        d as usize,
        seq as usize,
        scale,
    );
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
    flash::run::<32, _>(
        qkv,
        lens,
        flash::NoBias,
        &mut out,
        d as usize,
        seq as usize,
        scale,
    );
    #[cfg(not(feature = "tier-sm80"))]
    {
        let _ = (qkv, lens, &mut out, d, seq, scale);
        cuda_device::debug::trap();
    }
}

/// Buckets of MPNet's relative attention bias (`relative_attention_num_buckets`).
pub const BUCKETS: usize = 32;

/// MPNet's bucket of `key` seen from `query`, `relative_position_bucket(key - query)` with 32
/// buckets and maximum distance 128: keys after the query take buckets 16..32; distances below
/// 8 are their own bucket; from 8 on `8 + ⌊2·log2(n / 8)⌋ = 2 + ⌊log2(n²)⌋`, capped at 15, from
/// a leading-zero count instead of a float `log` (host twin: `ot_nn::reference::relbias::bucket`,
/// checked against PyTorch for every distance up to 600).
#[inline(always)]
pub fn mpnet_bucket(query: usize, key: usize) -> usize {
    let (base, n) = if key > query {
        (BUCKETS / 2, key - query)
    } else {
        (0, query - key)
    };
    if n < BUCKETS / 4 {
        return base + n;
    }
    // Every distance from 128 on is in the last bucket; the cap keeps `n²` small.
    let n = n.min(128) as u32;
    let log2_squared = (31 - (n * n).leading_zeros()) as usize;
    base + (2 + log2_squared).min(BUCKETS / 2 - 1)
}

/// Length-masked fused attention at head width 64 with MPNet's relative position bias, over
/// FP16 `qkv` `[batch · seq, 3d]` into FP16 `out` `[batch · seq, d]`; `bias` is the FP32
/// `[d / 64][32]` table; `d` is a multiple of 64.
#[kernel]
pub fn nattn_flash_relbias_h64(
    qkv: &[u16],
    lens: &[u32],
    bias: &[f32],
    mut out: DisjointSlice<u16>,
    d: u32,
    seq: u32,
    scale: f32,
) {
    #[cfg(feature = "tier-sm80")]
    flash::run::<64, _>(
        qkv,
        lens,
        flash::BucketBias {
            table: bias.as_ptr(),
        },
        &mut out,
        d as usize,
        seq as usize,
        scale,
    );
    #[cfg(not(feature = "tier-sm80"))]
    {
        let _ = (qkv, lens, bias, &mut out, d, seq, scale);
        cuda_device::debug::trap();
    }
}

/// DeBERTa-v2's disentangled-attention gather-add, mask and row softmax: FP16 probabilities
/// `[batch][heads][seq][ld]` from the FP32 content scores `[batch][heads][seq][ld]`, the FP32
/// `c2p` and `p2c` terms `[batch][heads][seq][span2]`, the `[2·seq - 1]` relative index table
/// and the item lengths (`seq <= ld`, `seq <= MAX_SEQ`). Grid `(seq, heads, batch)`, a multiple of 32
/// threads up to 1024. See [`deberta`].
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nattn_deberta_rel(
    scores: &[f32],
    c2p: &[f32],
    p2c: &[f32],
    index: &[u32],
    lens: &[u32],
    mut probs: DisjointSlice<u16>,
    heads: u32,
    seq: u32,
    ld: u32,
    span2: u32,
    scale: f32,
) {
    static mut ROW: SharedArray<f32, MAX_SEQ> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: raw pointers to this block's shared arrays, handed to `deberta::run` alone, which
    // the launcher's checks (`seq <= MAX_SEQ`, the buffer lengths) make safe to call.
    unsafe {
        let shared = (
            SharedArray::as_raw_mut_ptr(&raw mut ROW),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        );
        deberta::run(
            scores, c2p, p2c, index, lens, &mut probs, heads, seq, ld, span2, scale, shared,
        );
    }
}

/// [`nattn_deberta_rel`] with FP32 probabilities: the FP32 mode's attention, whose `P · V`
/// takes FP32 operands.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nattn_deberta_rel_f32(
    scores: &[f32],
    c2p: &[f32],
    p2c: &[f32],
    index: &[u32],
    lens: &[u32],
    mut probs: DisjointSlice<f32>,
    heads: u32,
    seq: u32,
    ld: u32,
    span2: u32,
    scale: f32,
) {
    static mut ROW: SharedArray<f32, MAX_SEQ> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: as in `nattn_deberta_rel`.
    unsafe {
        let shared = (
            SharedArray::as_raw_mut_ptr(&raw mut ROW),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        );
        deberta::run(
            scores, c2p, p2c, index, lens, &mut probs, heads, seq, ld, span2, scale, shared,
        );
    }
}
