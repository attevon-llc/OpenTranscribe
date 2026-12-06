// SPDX-License-Identifier: Apache-2.0
//! DeBERTa-v2's disentangled attention terms, the mask and the row softmax (plan section 3.2,
//! area `nattn`, row marked K1): the body of [`super::nattn_deberta_rel`].
//!
//! The unfused path (transformers 5.10.4 `modeling_deberta_v2.py`, `DisentangledSelfAttention`
//! with `pos_att_type = [p2c, c2p]` and shared keys) runs per item and head:
//!
//! 1. three FP32-output GEMMs: content `q·kᵀ` `[seq][seq]`, c2p `q·pkᵀ` `[seq][2·span]` and
//!    p2c `k·pqᵀ` `[seq][2·span]` (`pk`, `pq`: the key and query projections of the normalised
//!    relative embeddings);
//! 2. this kernel: for query `i` and key `j` with `c = index[i - j + seq - 1]`
//!    (`clamp(make_log_bucket_position(i - j) + span, 0, 2·span - 1)`, a host table),
//!    `s = (qk[i][j] + c2p[i][c] + p2c[j][c]) · scale` in FP32, `scale = 1 / sqrt(3 · head_dim)`;
//!    keys at or past the item's length masked; the row softmax (maximum, `expf`, FP32 sum);
//!    each probability rounded once to FP16 (`nattn_deberta_rel`) or kept in FP32
//!    (`nattn_deberta_rel_f32`, the FP32 mode). A query at or past the length has every key
//!    masked, which `masked_fill(finfo.min)` turns into `1 / seq` everywhere: written as such.
//!    The p2c gather of `transformers` is `p2c[j][clamp(-r(j, i) + span)]`; `r` is odd, so
//!    that is the same `c` (the host reference keeps the literal form and tests the identity);
//! 3. the `P · V` GEMM into the context.
//!
//! The softmax lives here, not in `wenc_softmax_rows`, until LN-K merges (plan section 7.1); it
//! also saves writing and re-reading the score row. One block per `(query, head, item)`; the
//! row's logits stay in shared memory between the passes. Rows of the content scores and the
//! probabilities are `ld >= seq` elements apart (the launcher rounds `seq` up to 8, so every
//! `(item, head)` matrix starts on the 16-byte boundary cuBLASLt needs); columns past `seq` are
//! neither read nor written. Host reference:
//! `ot_nn::reference::deberta::probabilities`.

use cuda_device::{DisjointSlice, thread};

use crate::common::{Act, block_max, block_sum};

/// Most positions a row may have: the shared row's size (DeBERTa-v3 takes 512).
pub const MAX_SEQ: usize = 1024;

/// The body of [`super::nattn_deberta_rel`] (FP16 probabilities) and
/// [`super::nattn_deberta_rel_f32`] (FP32, the FP32 mode); see the module docs.
///
/// # Safety
///
/// `row` and `scratch` are this block's shared row (`MAX_SEQ` values) and reduction scratch
/// (`MAX_WARPS`), used by nothing else; the buffers match the launcher's checks.
#[inline(always)]
#[expect(
    clippy::too_many_arguments,
    reason = "the kernel's parameter list, passed through"
)]
pub(super) unsafe fn run<P: Act>(
    scores: &[f32],
    c2p: &[f32],
    p2c: &[f32],
    index: &[u32],
    lens: &[u32],
    probs: &mut DisjointSlice<P>,
    heads: u32,
    seq: u32,
    ld: u32,
    span2: u32,
    scale: f32,
    (row, scratch): (*mut f32, *mut f32),
) {
    let (heads, seq, ld, span2) = (heads as usize, seq as usize, ld as usize, span2 as usize);
    let i = thread::blockIdx_x() as usize;
    let (h, g) = (thread::blockIdx_y() as usize, thread::blockIdx_z() as usize);
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let gh = g * heads + h;
    let valid = (lens[g] as usize).min(seq);
    // SAFETY: the launcher checks `probs` holds `batch · heads · seq` rows of `ld >= seq` and the
    // grid is `(seq, heads, batch)`, so this block's row is inside it and no other block writes
    // it.
    let out = unsafe { probs.as_mut_ptr().add((gh * seq + i) * ld) };
    if i >= valid {
        let uniform = P::store(1.0 / seq as f32);
        let mut j = tid;
        while j < seq {
            // SAFETY: as above, `j < seq`.
            unsafe { *out.add(j) = uniform };
            j += threads;
        }
        return;
    }

    // The launcher checks `seq <= MAX_SEQ`; each thread touches only its own elements of `row`
    // (`j ≡ tid` modulo the block), and only the block reductions touch `scratch`.
    // SAFETY: the launcher checks `scores` holds `batch · heads · seq` rows of `ld` and `c2p`
    // and `p2c` `batch · heads · seq` rows of `span2`; these are this block's rows.
    let (qk, c2p_row, p2c_rows) = unsafe {
        (
            scores.as_ptr().add((gh * seq + i) * ld),
            c2p.as_ptr().add((gh * seq + i) * span2),
            p2c.as_ptr().add(gh * seq * span2),
        )
    };

    let mut local = f32::NEG_INFINITY;
    let mut j = tid;
    while j < valid {
        // SAFETY: the launcher checks `index` holds `2·seq - 1` entries and `i, j < seq`; the
        // clamp keeps a bad entry inside the row instead of reading past it.
        let c = (unsafe { *index.as_ptr().add(i + seq - 1 - j) } as usize).min(span2 - 1);
        // SAFETY: `j < seq` and `c < span2`, inside the rows above.
        let s = unsafe { (*qk.add(j) + *c2p_row.add(c) + *p2c_rows.add(j * span2 + c)) * scale };
        // SAFETY: `j < seq <= MAX_SEQ`, this thread's element.
        unsafe { *row.add(j) = s };
        local = local.max(s);
        j += threads;
    }
    // SAFETY: every thread of the block calls it; `scratch` is the block's.
    let max = unsafe { block_max(local, scratch) };
    let mut local = 0.0f32;
    let mut j = tid;
    while j < valid {
        // SAFETY: this thread's element, written above.
        unsafe {
            let e = (*row.add(j) - max).exp();
            *row.add(j) = e;
            local += e;
        }
        j += threads;
    }
    // SAFETY: as above.
    let total = unsafe { block_sum(local, scratch) };
    let mut j = tid;
    while j < seq {
        // SAFETY: `j < seq`, inside this block's row; below `valid` the element is this thread's.
        unsafe {
            *out.add(j) = if j < valid {
                P::store(*row.add(j) / total)
            } else {
                P::store(0.0)
            }
        };
        j += threads;
    }
}
