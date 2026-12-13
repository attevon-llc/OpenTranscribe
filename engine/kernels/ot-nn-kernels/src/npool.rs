// SPDX-License-Identifier: Apache-2.0
//! Pooling of encoder outputs (area `npool`).
//!
//! - [`npool_mean`]: sentence-transformers 5.7.0 `models/Pooling.py` mean mode
//!   (`sum(token · mask) / clamp(sum(mask), 1e-9)`) and wav2vec2's sequence-classification mean
//!   over frames (`modeling_wav2vec2.py`, `Wav2Vec2ForSequenceClassification.forward`).
//! - [`npool_cls_tanh`]: `BertPooler`'s activation. The pooler's dense layer is a GEMM that reads
//!   the first token of each item directly, as a strided view (row stride `seq · d`, cudakit's
//!   `Matmul::with_strides`), so no gather kernel is needed; this applies `tanh` to its output.
//! - [`npool_l2norm`]: `models/Normalize.py`, `F.normalize(p = 2, dim = 1)`:
//!   `x / max(|x|₂, 1e-12)`.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use crate::blocked::BlockedSum;
use crate::common::{MAX_WARPS, block_sum, pair_of, word_of};

/// Masked mean over each item's first `lens[g]` rows (clamped to `seq`): `out[g][c] =
/// Σ_t x[g][t][c] / max(len, 1)`, FP32 sums in token order added in blocks ([`BlockedSum`]: a
/// sequential sum of a long clip's frames loses the small terms after a large prefix), FP32 out
/// (an item of length 0 gives zeros, as the clamp does).
///
/// `x` is FP16 `[batch · seq, d]` as words (`d` even), `out` FP32 `[batch, d]`. Grid
/// `(ceil(d / 2 / threads), batch)`; one thread per word of a row.
#[kernel]
pub fn npool_mean(x: &[u32], lens: &[u32], mut out: DisjointSlice<f32>, d: u32, seq: u32) {
    let (half_d, seq) = (d as usize / 2, seq as usize);
    let c = thread::blockIdx_x() as usize * thread::blockDim_x() as usize
        + thread::threadIdx_x() as usize;
    let g = thread::blockIdx_y() as usize;
    if c >= half_d {
        return;
    }
    let len = (lens[g] as usize).min(seq);
    let (mut lo, mut hi) = (BlockedSum::new(), BlockedSum::new());
    let mut t = 0;
    while t < len {
        let (a, b) = pair_of(x[(g * seq + t) * half_d + c]);
        lo.add(a);
        hi.add(b);
        t += 1;
    }
    let (lo, hi) = (lo.finish(), hi.finish());
    let count = len.max(1) as f32;
    let at = g * 2 * half_d + 2 * c;
    // SAFETY: the launcher checks `out` holds `batch · d` values; columns `2c` and `2c + 1` of
    // item `g` belong to this thread alone.
    unsafe {
        *out.as_mut_ptr().add(at) = lo / count;
        *out.as_mut_ptr().add(at + 1) = hi / count;
    }
}

/// `tanh` in place over FP16 values (the pooler's dense output), FP32 inside, rounded once.
///
/// `x` is the FP16 buffer as words; one thread per word, any 1-D grid that covers it.
#[kernel]
pub fn npool_cls_tanh(mut x: DisjointSlice<u32>) {
    if let Some(word) = x.get_mut(thread::index_1d()) {
        let (lo, hi) = pair_of(*word);
        *word = word_of(lo.tanh(), hi.tanh());
    }
}

/// `F.normalize`'s floor on the norm.
const NORM_FLOOR: f32 = 1e-12;

/// L2 normalisation of each FP32 row of `d` in place: `x / max(sqrt(Σ x²), 1e-12)`.
///
/// One block per row, a multiple of 32 threads.
#[kernel]
pub fn npool_l2norm(mut x: DisjointSlice<f32>, d: u32) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's shared array; only `block_sum` touches it.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let d = d as usize;
    let base = thread::blockIdx_x() as usize * d;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    // SAFETY: the launcher checks `x` holds whole rows; rows are disjoint across blocks and
    // each thread touches only its own elements of the row.
    let row = unsafe { x.as_mut_ptr().add(base) };
    let mut sum = 0.0f32;
    let mut i = tid;
    while i < d {
        // SAFETY: as above.
        let v = unsafe { *row.add(i) };
        sum += v * v;
        i += threads;
    }
    // SAFETY: every thread of the block calls it; `scratch` is the block's.
    let norm = unsafe { block_sum(sum, scratch) }.sqrt().max(NORM_FLOOR);
    let mut i = tid;
    while i < d {
        // SAFETY: as above.
        unsafe { *row.add(i) /= norm };
        i += threads;
    }
}
