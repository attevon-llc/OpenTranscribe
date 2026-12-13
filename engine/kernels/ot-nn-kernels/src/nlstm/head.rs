// SPDX-License-Identifier: Apache-2.0
//! One item's forward recurrence with a fused speech head and carried state (area `nlstm`, entry
//! `nlstm_recurrence_head`): Silero VAD v6's LSTM cell (hidden width 128) and its one-channel
//! head, `sigmoid(Σ_k relu(h_t[k]) · w[k] + b)` per step, for the GPU voice activity scan
//! (`docs/design/v080_gpu_silero_vad_plan.md`, kernel changes K1 and K3).
//!
//! It is [`super`]'s recurrence for a batch of one, with three differences, and leaves
//! `nlstm_recurrence` itself untouched, so GLiNER's launches run the same code:
//!
//! - **K1, the head in FP32.** `nlstm_recurrence` rounds its output `h` to FP16, which moves
//!   Silero's probability by more than the 1e-4 the VAD's parity contract allows (the plan,
//!   section 2). Here no `h` leaves the kernel: every block already loads the whole FP32 hidden
//!   vector of step `s` while it computes step `s + 1`, and warp 0 of block 0 reduces the head
//!   from that copy and writes one FP32 probability per step. After the last step block 0 loads
//!   the final hidden vector once more for the last probability, so every step is published.
//! - **K3, state in and out.** The initial `h` and `c` come from `state_in` instead of zero, and
//!   the last step writes the final `h` and `c` to `state_out`, so a scan that follows the decoder
//!   chains launches over consecutive blocks of steps and gets the bits of one long launch.
//! - **The bias is in the projection.** The host's input-gate product adds `b_ih + b_hh` in its
//!   epilogue, so each pre-activation is `(x·W_ihᵀ + b) + h·W_hhᵀ`, the order of the CPU port
//!   (`ot-engine-vad`'s `silero/recurrence.rs`), and the kernel takes no gate bias.
//!
//! The work split, the exchange words, the recurrent product and its sum order are
//! `nlstm_recurrence`'s with a tile of one item (the product's odd half-warp reads the zero second
//! row of the hidden tile, as there). `W_hh` is always staged in shared memory: Silero's is
//! `16 · 128` floats per block, and the host refuses a width whose rows do not fit.
//!
//! # Head numerics
//!
//! Lane `l` of warp 0 adds `relu(h[k]) · w[k]` with FMAs over the float4 groups `l, l + 32, …` in
//! input order, a butterfly over offsets 16, 8, 4, 2, 1 adds the lane sums in a fixed order, and
//! lane 0 writes `1 / (1 + exp(-(sum + bias)))`. Repeated runs are bitwise identical;
//! against the CPU port's sequential sum the difference is FP32 rounding.

use cuda_device::{DynamicSharedArray, kernel, launch_bounds, thread, warp};
use seq_macro::seq;

use super::{
    COLUMNS, GATES, K_LANES, Product, THREADS, UNITS, Vec4, fma, load_hidden_tile, publish,
    recurrent_product, sigmoid,
};

/// Lanes that split the hidden vector in the head's dot product: one warp.
const HEAD_LANES: usize = 32;

/// Rows of the hidden tile: the item, and the zero row the odd half-warp reads.
const TILE: usize = 2;

/// One cooperative launch: `steps` forward steps of one item from a given state, one speech
/// probability per step, the final state.
///
/// - `gates_x`: `[steps, 4 · hidden]`, row `t` the packed `x_t · W_ihᵀ + b_ih + b_hh`
/// - `weights`: `[4 · hidden, hidden]`, `W_hh` in packed rows
/// - `head`: `[hidden]`, the head's weights; `head_bias` its bias
/// - `state_in`: `[2 · hidden]`, the initial `h` then `c` (zeros for a new recording)
/// - `state_out`: `2 · hidden` floats, the final `h` then `c`; not `state_in`'s buffer
/// - `probs`: `steps` floats, the probability of each step
/// - `exchange`: `2 · hidden` zeroed words, private to this launch
/// - `hidden`: a multiple of [`UNITS`] and of 4
/// - `flag_base`: larger than every flag in `exchange` since it was zeroed
///
/// Launch `(hidden / UNITS, 1, 1)` blocks of [`THREADS`] threads cooperatively with
/// `4 · (16 · hidden + 2 · hidden + 32)` bytes of dynamic shared memory.
#[kernel]
#[launch_bounds(128)]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameters are its launch ABI; the host pushes them in this order"
)]
pub fn nlstm_recurrence_head(
    gates_x: &[f32],
    weights: &[f32],
    head: &[f32],
    state_in: &[f32],
    state_out: *mut f32,
    probs: *mut f32,
    exchange: *mut u64,
    head_bias: f32,
    steps: u32,
    hidden: u32,
    flag_base: u32,
) {
    let tid = thread::threadIdx_x() as usize;
    let group = thread::blockIdx_x() as usize;
    let (steps, hidden) = (steps as usize, hidden as usize);

    // Shared memory: this block's W_hh rows [16][hidden], the hidden tile [2][hidden], the
    // recurrent sums [2][16]; every offset is a multiple of 16 bytes.
    let smem: *mut f32 = DynamicSharedArray::<f32>::get();
    let w_rows = smem;
    // SAFETY: inside the dynamic shared memory the host sizes from `hidden`.
    let hidden_tile = unsafe { smem.add(COLUMNS * hidden) };
    // SAFETY: as above.
    let sums = unsafe { smem.add(COLUMNS * hidden + TILE * hidden) };

    let first_row = group * COLUMNS * hidden;
    // The block's rows in global memory; `weights` holds all 4 · hidden rows.
    let _ = &weights[first_row + COLUMNS * hidden - 1];
    // SAFETY: the bounds check above covers the block's 16 rows.
    let w_global = unsafe { weights.as_ptr().add(first_row) };
    let mut i = tid;
    while i < COLUMNS * hidden {
        // SAFETY: `i < 16 · hidden`, the block's weight rows.
        unsafe { *w_rows.add(i) = *w_global.add(i) };
        i += THREADS;
    }
    // Row 0 of the tile is the initial hidden vector, row 1 stays zero.
    let mut i = tid;
    while i < TILE * hidden {
        let value = if i < hidden { state_in[i] } else { 0.0 };
        // SAFETY: inside the hidden tile.
        unsafe { *hidden_tile.add(i) = value };
        i += THREADS;
    }
    thread::sync_threads();

    let lane = tid % 32;
    let product = Product {
        unit: tid / 32,
        half: lane / K_LANES,
        slice: lane % K_LANES,
    };
    // Warp 0 of block 0 computes the head.
    let head_warp = group == 0 && tid < HEAD_LANES;

    // Cell role: hidden unit `unit` of the item, threads 0..UNITS.
    let active = tid < UNITS;
    let hidden_unit = group * UNITS + tid % UNITS;
    let column = hidden_unit * GATES;
    let mut cell = if active {
        state_in[hidden + hidden_unit]
    } else {
        0.0
    };

    let mut s = 0;
    while s < steps {
        // The projection does not depend on the previous step, so its load overlaps the wait.
        let mut x_gates = [0.0f32; GATES];
        if active {
            let at = s * GATES * hidden + column;
            x_gates = [gates_x[at], gates_x[at + 1], gates_x[at + 2], gates_x[at + 3]];
        }

        if s > 0 {
            // Step `s - 1` wrote flag `flag_base + s` into parity `(s - 1) % 2`.
            // SAFETY: the slot is inside the exchange words.
            let slot = unsafe { exchange.add(((s - 1) % 2) * hidden) };
            load_hidden_tile(slot, hidden_tile, hidden, flag_base + s as u32);
            thread::sync_threads();
            if head_warp {
                let p = head_probability(hidden_tile, head, head_bias, hidden, lane);
                if lane == 0 {
                    // SAFETY: `s - 1 < steps`, inside `probs`; only this lane writes it.
                    unsafe { *probs.add(s - 1) = p };
                }
            }
        }
        recurrent_product(w_rows, hidden_tile, sums, hidden, 1, 1, product);
        thread::sync_threads();

        if active {
            // SAFETY: inside the sums and 16-byte aligned (`unit · 4` floats).
            let recurrent = unsafe { *(sums.add((tid % UNITS) * GATES) as *const Vec4) }.0;
            let mut pre = [0.0f32; GATES];
            seq!(G in 0..4 {
                pre[G] = x_gates[G] + recurrent[G];
            });
            let input_gate = sigmoid(pre[0]);
            let forget_gate = sigmoid(pre[1]);
            let candidate = pre[2].tanh();
            let output_gate = sigmoid(pre[3]);
            cell = forget_gate * cell + input_gate * candidate;
            let value = output_gate * cell.tanh();
            // Every step is published: the last one for block 0's final head.
            // SAFETY: inside the exchange words; only this thread writes the word this step.
            unsafe {
                publish(
                    exchange.add((s % 2) * hidden + hidden_unit),
                    value,
                    flag_base + s as u32 + 1,
                );
            }
            if s + 1 == steps {
                // SAFETY: `hidden_unit < hidden`, inside the `2 · hidden` floats of
                // `state_out`, and only this thread writes these two.
                unsafe {
                    *state_out.add(hidden_unit) = value;
                    *state_out.add(hidden + hidden_unit) = cell;
                }
            }
        }
        s += 1;
    }

    // The last step's probability, from its published hidden vector.
    if group == 0 && steps > 0 {
        // SAFETY: inside the exchange words.
        let slot = unsafe { exchange.add(((steps - 1) % 2) * hidden) };
        load_hidden_tile(slot, hidden_tile, hidden, flag_base + steps as u32);
        thread::sync_threads();
        if head_warp {
            let p = head_probability(hidden_tile, head, head_bias, hidden, lane);
            if lane == 0 {
                // SAFETY: `steps - 1 < steps`, inside `probs`; only this lane writes it.
                unsafe { *probs.add(steps - 1) = p };
            }
        }
    }
}

/// `sigmoid(Σ_k relu(h[k]) · head[k] + bias)` over row 0 of the hidden tile, reduced by one
/// warp; every lane returns the same value.
#[inline(always)]
fn head_probability(
    hidden_tile: *const f32,
    head: &[f32],
    bias: f32,
    hidden: usize,
    lane: usize,
) -> f32 {
    let groups = hidden / 4;
    let mut acc = 0.0f32;
    let mut group = lane;
    while group < groups {
        // SAFETY: `4 · group < hidden`, inside row 0, 16-byte aligned (`hidden` is a multiple
        // of 4).
        let h = unsafe { *(hidden_tile.add(4 * group) as *const Vec4) }.0;
        let k = 4 * group;
        acc = fma(h[0].max(0.0), head[k], acc);
        acc = fma(h[1].max(0.0), head[k + 1], acc);
        acc = fma(h[2].max(0.0), head[k + 2], acc);
        acc = fma(h[3].max(0.0), head[k + 3], acc);
        group += HEAD_LANES;
    }
    acc += warp::shuffle_xor_f32(acc, 16);
    acc += warp::shuffle_xor_f32(acc, 8);
    acc += warp::shuffle_xor_f32(acc, 4);
    acc += warp::shuffle_xor_f32(acc, 2);
    acc += warp::shuffle_xor_f32(acc, 1);
    sigmoid(acc + bias)
}
