// SPDX-License-Identifier: Apache-2.0
//! Activations of classifier logits (plan section 3.2, area `nhead`): the text-classification
//! pipeline's `function_to_apply` (transformers 5.10.4 `pipelines/text_classification.py`,
//! `sigmoid` and `softmax`), and wav2vec2's softmax over the gender labels. Logits are FP32, the
//! classifier GEMM's output type; probabilities are FP32.

use cuda_device::{DisjointSlice, kernel, thread, warp};

/// Most logits per row [`nhead_softmax`] takes: two per lane of one warp.
pub const MAX_LOGITS: usize = 64;

/// `1 / (1 + exp(-x))` in place over FP32 logits; one thread per value, any 1-D grid.
#[kernel]
pub fn nhead_sigmoid(mut x: DisjointSlice<f32>) {
    if let Some(v) = x.get_mut(thread::index_1d()) {
        *v = 1.0 / (1.0 + (-*v).exp());
    }
}

/// Softmax in place over each row of `n` (at most [`MAX_LOGITS`]) FP32 logits: the row maximum
/// subtracted, `exp`, divided by the sum, as the pipeline's numpy softmax.
///
/// One warp per row: grid `rows`, 32 threads; lane `l` holds logits `l` and `l + 32`.
#[kernel]
pub fn nhead_softmax(mut x: DisjointSlice<f32>, n: u32) {
    let n = n as usize;
    let lane = thread::threadIdx_x() as usize;
    let base = thread::blockIdx_x() as usize * n;
    // SAFETY: the launcher checks `x` holds whole rows of `n <= 64`; lane `l` touches only
    // elements `l` and `l + 32` of its block's row.
    let row = unsafe { x.as_mut_ptr().add(base) };
    // SAFETY: as above, for every read and write below.
    let read = |i: usize| if i < n { unsafe { *row.add(i) } } else { f32::NEG_INFINITY };
    let (a, b) = (read(lane), read(lane + 32));
    let mut max = a.max(b);
    let mut offset = 16u32;
    while offset > 0 {
        max = max.max(warp::shuffle_xor_f32(max, offset));
        offset >>= 1;
    }
    let (ea, eb) = ((a - max).exp(), (b - max).exp());
    let mut sum = ea + eb;
    let mut offset = 16u32;
    while offset > 0 {
        sum += warp::shuffle_xor_f32(sum, offset);
        offset >>= 1;
    }
    if lane < n {
        // SAFETY: as above.
        unsafe { *row.add(lane) = ea / sum };
    }
    if lane + 32 < n {
        // SAFETY: as above.
        unsafe { *row.add(lane + 32) = eb / sum };
    }
}
