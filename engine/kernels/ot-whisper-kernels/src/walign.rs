// SPDX-License-Identifier: Apache-2.0
//! Alignment-head post-processing: what CTranslate2's `align`
//! does to the captured cross-attention before DTW (`compute_alignments` and its caller,
//! `src/models/whisper.cc:386-560` at v4.8.4), on the device, so one FP16 matrix of
//! `(text tokens + 1) × num_frames` per window crosses to the host.
//!
//! Per item (one replay row): the attention of each alignment head, cropped to the item's
//! encoder frames and renormalised over them (upstream softmaxes the cropped scores; the decoder
//! captured probabilities over all frames, so dividing by the cropped sum is the same
//! distribution); z-normalised over the tokens (`LayerNorm(-2, 0)`: mean and
//! `max(E[x²] - mean², 0)`, epsilon 0, as `src/cpu/kernels.cc:499-530`); median-filtered over
//! frames ([`median`], width 7, or 3 for a model that says so); averaged over the heads; rows
//! `first ..= first + text` kept. Every stage is stored as FP16, as upstream's FP16 tensors are.
//! Two kernels, because the normalisation needs every token of a head and the head mean needs
//! every head of a token; a model aligned without the normalisation (and so without the
//! renormalisation) skips the first.
//!
//! Host reference: `ot_whisper::reference::align::post`. mimizuku's `src/align.rs:8-62` (at
//! `0a0aced`) is the CPU form of the same steps.

pub mod median;

use cuda_device::{DisjointSlice, SharedArray, kernel, thread, warp};

use crate::common::{f16_of, f32_of};
use median::{NARROW, RANK, WIDTH, median3, median7, reflect};

/// Tokens a replayed sequence holds at most (`max_target_positions`); sizes the shared sums.
pub const MAX_POSITIONS: usize = 448;

/// Words of an item record in `items`, all `i32`.
pub mod item {
    /// Tokens of the replayed sequence, start sequence and end token included.
    pub const TOKENS: usize = 0;
    /// Index of the first row kept (the start sequence's length: `<|notimestamps|>`'s row).
    pub const FIRST: usize = 1;
    /// Encoder frames of the window (`num_frames / 2`); 0 aligns nothing.
    pub const FRAMES: usize = 2;
    /// Offset of the item's output matrix in `out`, in elements.
    pub const OUT_OFFSET: usize = 3;
    /// Words per record.
    pub const WORDS: usize = 4;
}

/// Renormalises and z-normalises one head of one item in place in `align`
/// `[A][T][heads][pitch]` (FP16 bits): grid `(heads, A)`, a multiple of 32 threads.
#[kernel]
pub fn walign_norm(
    mut align: DisjointSlice<u16>,
    items: &[i32],
    heads: u32,
    positions: u32,
    pitch: u32,
) {
    static mut SUMS: SharedArray<f32, MAX_POSITIONS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to this block's shared array; fenced by the barrier below.
    let sums = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SUMS) };
    let (h, a) = (thread::blockIdx_x() as usize, thread::blockIdx_y() as usize);
    let (heads, t, pitch) = (heads as usize, positions as usize, pitch as usize);
    let n = (items[a * item::WORDS + item::TOKENS] as usize)
        .min(t)
        .min(MAX_POSITIONS);
    let nf = (items[a * item::WORDS + item::FRAMES] as usize).min(pitch);
    if n == 0 || nf == 0 {
        return;
    }
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let (lane, warps, w) = (warp::lane_id() as usize, threads / 32, tid / 32);
    let at = |i: usize, f: usize| ((a * t + i) * heads + h) * pitch + f;
    let base = align.as_mut_ptr();
    // SAFETY (this block): every index is inside item `a`'s rows of head `h`, checked by the
    // launcher; this block alone touches them, and each thread writes only frames it read.
    unsafe {
        let mut i = w;
        while i < n {
            let mut s = 0.0f32;
            let mut f = lane;
            while f < nf {
                s += f32_of(*base.add(at(i, f)));
                f += 32;
            }
            let mut offset = 16u32;
            while offset > 0 {
                s += warp::shuffle_xor_f32(s, offset);
                offset >>= 1;
            }
            if lane == 0 {
                *sums.add(i) = 1.0 / s;
            }
            i += warps;
        }
        thread::sync_threads();
        let count = n as f32;
        let mut f = tid;
        while f < nf {
            let (mut s, mut ss) = (0.0f32, 0.0f32);
            let mut i = 0;
            while i < n {
                let q = f32_of(f16_of(f32_of(*base.add(at(i, f))) * *sums.add(i)));
                s += q;
                ss += q * q;
                i += 1;
            }
            let mean = s / count;
            let rstd = 1.0 / (ss / count - mean * mean).max(0.0).sqrt();
            let mut i = 0;
            while i < n {
                let q = f32_of(f16_of(f32_of(*base.add(at(i, f))) * *sums.add(i)));
                *base.add(at(i, f)) = f16_of((q - mean) * rstd);
                i += 1;
            }
            f += threads;
        }
    }
}

/// The median-filtered head mean of rows `first .. tokens - 1` of each item, after
/// [`walign_norm`], into `out` at the item's offset, `[rows][frames]` FP16, median-filtered
/// with `width` 7 or [`NARROW`] (any other value is 7): grid `(max rows, A)`, a multiple of 32
/// threads. The mean is over the heads whose filtered value is finite (NaN when none is): a head
/// whose cropped FP16 probabilities of a token all rounded to 0 is NaN everywhere after
/// [`walign_norm`] and would otherwise blank the whole matrix (`reference::align`, step 4).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn walign_post(
    align: &[u16],
    items: &[i32],
    mut out: DisjointSlice<u16>,
    heads: u32,
    positions: u32,
    pitch: u32,
    width: u32,
) {
    let (o, a) = (thread::blockIdx_x() as usize, thread::blockIdx_y() as usize);
    let (heads, t, pitch) = (heads as usize, positions as usize, pitch as usize);
    let record = &items[a * item::WORDS..(a + 1) * item::WORDS];
    let n = (record[item::TOKENS] as usize).min(t);
    let first = record[item::FIRST] as usize;
    let nf = (record[item::FRAMES] as usize).min(pitch);
    let offset = record[item::OUT_OFFSET] as usize;
    if nf == 0 || first + o + 1 >= n {
        return;
    }
    let i = first + o;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let at = |h: usize, f: usize| ((a * t + i) * heads + h) * pitch + f;
    let narrow = width as usize == NARROW;
    let dst = out.as_mut_ptr();
    let mut f = tid;
    while f < nf {
        let (mut acc, mut finite) = (0.0f32, 0u32);
        let mut h = 0;
        while h < heads {
            let value = if narrow && nf > NARROW / 2 {
                median3(
                    f32_of(align[at(h, reflect(f, -1, nf))]),
                    f32_of(align[at(h, f)]),
                    f32_of(align[at(h, reflect(f, 1, nf))]),
                )
            } else if !narrow && nf > RANK {
                let mut window = [0.0f32; WIDTH];
                let mut d = 0;
                while d < WIDTH {
                    window[d] = f32_of(align[at(h, reflect(f, d as isize - RANK as isize, nf))]);
                    d += 1;
                }
                median7(window)
            } else {
                f32_of(align[at(h, f)])
            };
            if value.is_finite() {
                acc += value;
                finite += 1;
            }
            h += 1;
        }
        let mean = if finite == 0 {
            f32::NAN
        } else {
            acc / finite as f32
        };
        // SAFETY: the launcher checks every item's matrix lies inside `out`; one thread per
        // element.
        unsafe { *dst.add(offset + o * nf + f) = f16_of(mean) };
        f += threads;
    }
}
