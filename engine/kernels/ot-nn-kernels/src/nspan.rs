// SPDX-License-Identifier: Apache-2.0
//! GLiNER's span glue (plan section 3.2, area `nspan`): the two gathers between cuBLASLt
//! products of gliner 0.2.30's `UniEncoderSpanModel` (`modeling/utils.py`,
//! `modeling/span_rep.py`).
//!
//! - [`nspan_first_subtoken`]: `extract_first_word_embeddings` (`subtoken_pooling = first`) and
//!   `extract_prompt_features` (`embed_ent_token = true`): rows of the encoder's output picked by
//!   an index table, a row of zeros for index -1 (a word with no sub-token, a padded label);
//!   [`nspan_first_subtoken_f32`] reads the FP32 mode's encoder output and rounds to FP16.
//! - [`nspan_markerv0`]: `SpanMarkerV0`'s first `out_project` layer over `relu([start ‖ end])`,
//!   which is linear in the concatenation: the products `A = relu(start)·W_aᵀ` and
//!   `B = relu(end)·W_bᵀ` run once per word, and this adds them per span, with the bias and the
//!   ReLU: `out[r][s][k] = relu(A[r][s] + B[r][s + k] + bias)`, FP32 sums rounded once to FP16.
//!
//! Spans past the text (`s + k >= lens[r]`) are zeros: PyTorch scores them as span `(0, 0)` and
//! its decoder drops them, so no caller reads them.

use cuda_device::{DisjointSlice, kernel, thread};

use crate::common::f16_of;

/// An FP16 pair of quiet NaNs: the row an index past the input gets, so the defect shows.
const NAN_PAIR: u32 = 0x7e00_7e00;

/// `out[r] = x[index[r]]` over FP16 rows of `d` (as `d / 2` words), zeros for a negative
/// index, NaNs for one past `x`.
///
/// Grid `(ceil(d / 2 / threads), rows)`; one thread per word of a row.
#[kernel]
pub fn nspan_first_subtoken(x: &[u32], index: &[i32], mut out: DisjointSlice<u32>, half_d: u32) {
    let half_d = half_d as usize;
    let c = thread::blockIdx_x() as usize * thread::blockDim_x() as usize
        + thread::threadIdx_x() as usize;
    let r = thread::blockIdx_y() as usize;
    if c >= half_d {
        return;
    }
    let i = index[r];
    let value = if i < 0 {
        0
    } else if (i as usize + 1) * half_d <= x.len() {
        x[i as usize * half_d + c]
    } else {
        NAN_PAIR
    };
    // SAFETY: the launcher checks `out` holds `rows · d / 2` words; word `c` of row `r` is this
    // thread's alone.
    unsafe { *out.as_mut_ptr().add(r * half_d + c) = value };
}

/// [`nspan_first_subtoken`] from the FP32 mode's encoder output: FP32 rows of `d` in, each
/// value rounded once to FP16 (the head's precision), a NaN for an index past `x`.
///
/// Grid `(ceil(d / threads), rows)`; one thread per value of a row.
#[kernel]
pub fn nspan_first_subtoken_f32(x: &[f32], index: &[i32], mut out: DisjointSlice<u16>, d: u32) {
    let d = d as usize;
    let c = thread::blockIdx_x() as usize * thread::blockDim_x() as usize
        + thread::threadIdx_x() as usize;
    let r = thread::blockIdx_y() as usize;
    if c >= d {
        return;
    }
    let i = index[r];
    let value = if i < 0 {
        0
    } else if (i as usize + 1) * d <= x.len() {
        f16_of(x[i as usize * d + c])
    } else {
        NAN_PAIR as u16
    };
    // SAFETY: the launcher checks `out` holds `rows · d` values; value `c` of row `r` is this
    // thread's alone.
    unsafe { *out.as_mut_ptr().add(r * d + c) = value };
}

/// `out[r][s][k][j] = relu(a[r·words + s][j] + b[r·words + s + k][j] + bias[j])` rounded to
/// FP16 for `s + k < lens[r]`, else 0; `a` and `b` FP32 `[rows · words, wide]`, `bias` FP32
/// `[wide]`, `out` FP16 `[rows · words · max_width, wide]`.
///
/// Grid `(ceil(wide / threads), rows · words · max_width)`; one thread per column.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nspan_markerv0(
    a: &[f32],
    b: &[f32],
    bias: &[f32],
    lens: &[u32],
    mut out: DisjointSlice<u16>,
    words: u32,
    max_width: u32,
    wide: u32,
) {
    let (words, max_width, wide) = (words as usize, max_width as usize, wide as usize);
    let j = thread::blockIdx_x() as usize * thread::blockDim_x() as usize
        + thread::threadIdx_x() as usize;
    let span = thread::blockIdx_y() as usize;
    if j >= wide {
        return;
    }
    let (r, s, k) = (
        span / (words * max_width),
        span / max_width % words,
        span % max_width,
    );
    let value = if s + k < (lens[r] as usize).min(words) {
        let start = a[(r * words + s) * wide + j];
        let end = b[(r * words + s + k) * wide + j];
        f16_of((start + end + bias[j]).max(0.0))
    } else {
        0
    };
    // SAFETY: the launcher checks `out` holds `rows · words · max_width · wide` values;
    // column `j` of span `span` is this thread's alone.
    unsafe { *out.as_mut_ptr().add(span * wide + j) = value };
}
