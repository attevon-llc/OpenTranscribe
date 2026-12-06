// SPDX-License-Identifier: Apache-2.0
//! Embedding gather fused with the layer norm (plan section 3.2, area `nembed`).
//!
//! `nembed_ln` is the embedding block of the BERT family: `BertEmbeddings` (word + token type +
//! absolute position, then `LayerNorm`), the RoBERTa / XLM-R variant (positions start after
//! `padding_idx`, padded tokens take `padding_idx` itself:
//! `xlm_roberta/modeling_xlm_roberta.py` `create_position_ids_from_input_ids`) and
//! `DebertaV2Embeddings` (no position table when `position_biased_input` is false, no token
//! types, the normalised row multiplied by the attention mask). Transformers 5.10.4.
//!
//! The rows are summed in FP32 (word, then token type, then position, `BertEmbeddings`' order)
//! into shared memory, normalised with FP32 statistics exactly as `wenc_layernorm` does (two
//! passes, CUDA's `rsqrtf`), and rounded once to FP16 (`nembed_ln`) or kept in FP32
//! (`nembed_ln_f32`, the FP32 mode: FP32 tables and rows, the same arithmetic). An id,
//! position or token type outside its table writes a row of NaN, so a bad input is visible
//! downstream and never a stray read.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use crate::common::{Act, MAX_WARPS, block_sum, rsqrt};

/// Widest model row the kernel takes (XLM-R large, 1,024); the shared row's size.
pub const MAX_D: usize = 1024;

/// One block per token row `r` of `[batch · seq, d]`: `out[r] = layernorm(word[ids[r]] +
/// types[type_ids[r]] + pos[p]) · w + b`, FP16.
///
/// - `lens[g]` valid tokens of item `g = r / seq` (clamped to `seq`); `t = r % seq`.
/// - `pos` `[positions, d]`, empty for none; `p = t + pos_offset` for a valid token, and for a
///   padded one too when `pad_position < 0` (BERT), else `pad_position` (RoBERTa's
///   `padding_idx`).
/// - `type_table` `[types, d]`, empty for none; `type_ids` empty means type 0 everywhere.
/// - `mask_out != 0` zeroes padded rows after the norm (DeBERTa-v2).
///
/// `d` even and at most [`MAX_D`]; a multiple of 32 threads per block (the launcher uses 128).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nembed_ln(
    ids: &[i32],
    lens: &[u32],
    word: &[u16],
    pos: &[u16],
    type_ids: &[i32],
    type_table: &[u16],
    w: &[u16],
    b: &[u16],
    mut out: DisjointSlice<u16>,
    d: u32,
    seq: u32,
    pos_offset: i32,
    pad_position: i32,
    eps: f32,
    mask_out: u32,
) {
    static mut ROW: SharedArray<f32, MAX_D> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: raw pointers to this block's shared arrays, handed to `embed_ln` alone.
    let shared = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut ROW),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        )
    };
    // SAFETY: the launcher's checks are `embed_ln`'s contract.
    unsafe {
        embed_ln(
            (ids, lens, type_ids),
            (word, pos, type_table, w, b),
            &mut out,
            (d, seq, pos_offset, pad_position, eps, mask_out),
            shared,
        );
    }
}

/// [`nembed_ln`] in the FP32 mode: FP32 tables, FP32 rows, the same arithmetic with no
/// rounding.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nembed_ln_f32(
    ids: &[i32],
    lens: &[u32],
    word: &[f32],
    pos: &[f32],
    type_ids: &[i32],
    type_table: &[f32],
    w: &[f32],
    b: &[f32],
    mut out: DisjointSlice<f32>,
    d: u32,
    seq: u32,
    pos_offset: i32,
    pad_position: i32,
    eps: f32,
    mask_out: u32,
) {
    static mut ROW: SharedArray<f32, MAX_D> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: as in `nembed_ln`.
    let shared = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut ROW),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        )
    };
    // SAFETY: as in `nembed_ln`.
    unsafe {
        embed_ln(
            (ids, lens, type_ids),
            (word, pos, type_table, w, b),
            &mut out,
            (d, seq, pos_offset, pad_position, eps, mask_out),
            shared,
        );
    }
}

/// The word, position and token type tables and the norm's weight and bias of one call.
type Tables<'a, T> = (&'a [T], &'a [T], &'a [T], &'a [T], &'a [T]);

/// The body of both entries, in the precision of `T`.
///
/// # Safety
///
/// `out` holds `batch · seq` rows of `d` (the launcher checks it), `d <= MAX_D`, and `shared`
/// is this block's `ROW` (`MAX_D` values) and reduction scratch (`MAX_WARPS`), used by nothing
/// else.
#[inline(always)]
unsafe fn embed_ln<T: Act>(
    (ids, lens, type_ids): (&[i32], &[u32], &[i32]),
    (word, pos, type_table, w, b): Tables<'_, T>,
    out: &mut DisjointSlice<T>,
    (d, seq, pos_offset, pad_position, eps, mask_out): (u32, u32, i32, i32, f32, u32),
    (row, scratch): (*mut f32, *mut f32),
) {
    let (d, seq) = (d as usize, seq as usize);
    let r = thread::blockIdx_x() as usize;
    let (g, t) = (r / seq, r % seq);
    let valid = t < (lens[g] as usize).min(seq);
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );

    let id = ids[r];
    let word_ok = id >= 0 && (id as usize) < word.len() / d;
    let position = if valid || pad_position < 0 {
        t as i32 + pos_offset
    } else {
        pad_position
    };
    let pos_ok = pos.is_empty() || (position >= 0 && (position as usize) < pos.len() / d);
    let kind = if type_ids.is_empty() { 0 } else { type_ids[r] };
    let type_ok =
        type_table.is_empty() || (kind >= 0 && (kind as usize) < type_table.len() / d);
    let base = r * d;
    if !(word_ok && pos_ok && type_ok) {
        let mut i = tid;
        while i < d {
            // SAFETY: `out` holds `batch · seq` rows of `d` (the caller's contract); this
            // thread writes only its own elements of row `r`.
            unsafe { *out.as_mut_ptr().add(base + i) = T::NAN };
            i += threads;
        }
        return;
    }

    let mut sum = 0.0f32;
    let mut i = tid;
    while i < d {
        let mut v = word[id as usize * d + i].load();
        if !type_table.is_empty() {
            v += type_table[kind as usize * d + i].load();
        }
        if !pos.is_empty() {
            v += pos[position as usize * d + i].load();
        }
        // SAFETY: `i < d <= MAX_D`; this thread owns element `i` of the shared row.
        unsafe { *row.add(i) = v };
        sum += v;
        i += threads;
    }
    // SAFETY: every thread of the block reaches this call (the early return above is taken by
    // the whole block, whose threads share `r`); `scratch` is the block's.
    let mean = unsafe { block_sum(sum, scratch) } / d as f32;
    let mut var = 0.0f32;
    let mut i = tid;
    while i < d {
        // SAFETY: this thread wrote element `i` above.
        let c = unsafe { *row.add(i) } - mean;
        var += c * c;
        i += threads;
    }
    // SAFETY: as above.
    let rstd = rsqrt(unsafe { block_sum(var, scratch) } / d as f32 + eps);
    let mut i = tid;
    while i < d {
        let value = if mask_out != 0 && !valid {
            0.0
        } else {
            // SAFETY: this thread wrote element `i` above.
            (unsafe { *row.add(i) } - mean) * rstd * w[i].load() + b[i].load()
        };
        // SAFETY: as for the NaN row above.
        unsafe { *out.as_mut_ptr().add(base + i) = T::store(value) };
        i += threads;
    }
}
