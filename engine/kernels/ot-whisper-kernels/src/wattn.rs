// SPDX-License-Identifier: Apache-2.0
//! Fused encoder self-attention, `softmax(q kᵀ / 8) v` per head, for the sm_80 tier (WN plan
//! section 2.4, row 10).
//!
//! It reads Q, K and V from the fused QKV projection `[batch · frames, 3d]` (a zero K bias,
//! `ot_whisper::layout`) and writes the merged context `[batch · frames, d]` for the output
//! projection, so the `frames × frames` scores (90 MB per turbo window) never reach memory. The
//! algorithm is mimizuku's `enc_flash` (`whisper.cu:164-302` at `0a0aced`), as PyTorch's SDPA
//! runs it: FP32 scores from `mma.sync.m16n8k16`, an online softmax with `expf` as mimizuku, the
//! probabilities rounded to FP16 for `P · V`, the output divided by the row sum and rounded once.
//! It agrees with a plain softmax to accumulation order, not bit for bit (WN-2).
//!
//! The cuda-oxide idioms are scriptrs' `attention_rel_pos_f16`: tiles staged with `cp.async`
//! through macros (a shared-memory pointer cannot cross a function boundary), fragment loops
//! unrolled with `seq!` so the accumulators stay in registers, and **dynamic** shared memory
//! sized by [`shared_bytes`], so the warp count is a launch choice (LN-H tunes it). Grid
//! `(ceil(frames / (16 · warps)), heads, batch)`, `32 · warps` threads.
//!
//! The kernel needs `mma.sync` and `cp.async`, which cuda-oxide only emits for sm_80 and newer:
//! the sm_75 variant of this area traps, and the host never loads it (`ot_whisper::kernels`).

#[cfg(feature = "tier-sm80")]
mod flash;

use cuda_device::{DisjointSlice, kernel};

/// Head width the kernel is unrolled for; every Whisper model's.
pub const HEAD_DIM: usize = 64;

/// Keys per tile of the online softmax.
pub const KEY_TILE: usize = 64;

/// Shared row stride of a staged tile, in halves: 144 bytes, so rows stay 16-byte aligned and
/// the eight rows one `ldmatrix` reads fall in distinct banks (mimizuku's `ALD`).
pub const TILE_ROW: usize = HEAD_DIM + 8;

/// Dynamic shared memory of a block of `warps` warps, in bytes: its `16 · warps` query rows and
/// two double-buffered key and value tiles. Four warps take 46,080 bytes, mimizuku's static
/// size (plan F4); above 48 KiB the launcher opts the kernel in.
pub const fn shared_bytes(warps: usize) -> usize {
    (16 * warps + 4 * KEY_TILE) * TILE_ROW * 2
}

/// Fused encoder self-attention over FP16 `qkv` `[batch · frames, 3d]` into FP16 `out`
/// `[batch · frames, d]`; `d` is a multiple of 64, the scale is `1 / 8`.
#[kernel]
pub fn wattn_enc_flash_f16(qkv: &[u16], mut out: DisjointSlice<u16>, d: u32, frames: u32) {
    #[cfg(feature = "tier-sm80")]
    flash::run(qkv, &mut out, d as usize, frames as usize);
    #[cfg(not(feature = "tier-sm80"))]
    {
        let _ = (qkv, &mut out, d, frames);
        cuda_device::debug::trap();
    }
}
