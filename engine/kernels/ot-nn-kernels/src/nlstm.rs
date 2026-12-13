// SPDX-License-Identifier: Apache-2.0
//! The recurrence of one LSTM layer direction with the hidden width as a launch parameter (plan
//! section 3.2, area `nlstm`): GLiNER's `LstmSeq2SeqEncoder`, a bidirectional
//! `torch.nn.LSTM(batch_first=True)` over `pack_padded_sequence` lengths (gliner 0.2.30
//! `modeling/layers.py`), hidden width 384 at gliner-pii-base.
//!
//! The input projection `x · W_ihᵀ` of every step is a GEMM plan before this kernel (the host's
//! `ot_nn::kernels::lstm::BiLstm`). One cooperative launch of [`nlstm_recurrence`] then runs
//! every step of one direction: `h_{t-1} · W_hhᵀ`, the gates, the cell update and the hidden
//! output. The bidirectional layer is two launches, one per direction.
//!
//! The persistent design and the hidden-state exchange follow speakrs's `spk_lstm_recurrence`
//! (`crates/speakrs-cuda-kernels/src/lstm.rs` at `f359ab1`, Apache-2.0), whose width is fixed at
//! 128 with the recurrent weights in registers. Here the width is a parameter, so a block keeps
//! its slice of `W_hh` in dynamic shared memory instead, and items carry their own lengths.
//!
//! # Layout
//!
//! Gate rows are packed unit-major: packed row `unit * 4 + gate`, gates in PyTorch's order
//! `[i, f, g, o]` (`torch.nn.LSTM` docs: `weight_ih_l[k]` is `(W_ii|W_if|W_ig|W_io)`), so the
//! four gates of a unit are adjacent in the projection's columns, the weights and the bias.
//!
//! # Work split
//!
//! A launch has `hidden / UNITS` blocks per batch tile of up to `tile_rows` items. Block
//! `(g, tile)` owns hidden units `UNITS·g ..UNITS·g + UNITS` of every item in its tile, so all
//! four gates of a unit stay in one block and the cell state stays in a register. Its 16 packed
//! rows of `W_hh` (16 × hidden FP32) are copied to shared memory once per launch when
//! `weights_shared` is set; a direction's `W_hh` is `16 · hidden²` bytes, so past about 512 units
//! it outgrows the shared memory of a whole consumer GPU, and the host then clears the flag and
//! the blocks read their rows from global memory (L2) every step instead. Warp `u`
//! computes the four gates of the block's unit `u`; its two half-warps take alternate items, and
//! the 16 lanes of a half-warp split the hidden inputs into float4 groups `slice, slice + 16, …`.
//! A butterfly over the 16 lanes adds the partial products in a fixed order.
//!
//! # Exchanging the hidden state
//!
//! Each step needs the whole previous hidden vector of its items, which `hidden / UNITS` blocks
//! produce. As in speakrs, a block publishes each hidden value as one 64-bit word, the value's
//! bits in the low half and a step flag in the high half, into a state buffer with one slot per
//! step parity; each relaxed load has the size and address of its naturally aligned store, so
//! single-copy atomicity keeps flag and value together and a reader needs no fence. The slot of
//! step `s` is rewritten at step `s + 2` only after every block has read it, because no block
//! finishes step `s + 1` before all blocks published it, which they do after reading step `s`.
//! Readers spin until every flag they need matches, so every block of a launch must be resident:
//! the host launches cooperatively within the device's capacity. Flags are `flag_base + s + 1`;
//! the host zeroes the state before a launch.
//!
//! # Lengths
//!
//! As `pack_padded_sequence`: item `b` runs `lens[b]` steps; the forward direction reads
//! `t = s`, the reverse direction `t = lens[b] - 1 - s`, so it starts at the item's last valid
//! position, not at the padded end. The initial hidden and cell states are zero. At steps
//! `s >= lens[b]` the item writes zero to output position `s`, which is `pad_packed_sequence`'s
//! padding.
//!
//! # Numerics
//!
//! FP32 throughout, round-to-nearest; the hidden state is exchanged in FP32 and only the output is
//! rounded once to FP16. Each pre-activation is `(x·W_ihᵀ + h·W_hhᵀ) + (b_ih + b_hh)`. The
//! recurrent dot product is per-lane FMA chains in input order, then the butterfly, so repeated
//! runs are bitwise identical. `sigmoid` is `1 / (1 + exp(-x))` and `tanh` libdevice's, as the
//! other areas call them.
//!
//! # The speech-head entry
//!
//! `nlstm_recurrence_head` (module `head`) is this recurrence for one item with Silero VAD's
//! speech head fused in, FP32 probabilities out, and the initial state in and the final state out;
//! it reuses the helpers below and leaves `nlstm_recurrence` unchanged.

use cuda_device::{DynamicSharedArray, kernel, launch_bounds, ptx_asm, thread, warp};
use seq_macro::seq;

use crate::common::f16_of;

mod head;

/// Threads per block; the host launches exactly this many.
pub const THREADS: usize = 128;
/// Hidden units owned by one block; the host launches `hidden / UNITS` blocks along x.
pub const UNITS: usize = 4;
/// Gates per hidden unit.
const GATES: usize = 4;
/// Packed gate rows (and recurrent sums) owned by one block.
const COLUMNS: usize = UNITS * GATES;
/// Most items per batch tile: one cell thread per (item, unit).
pub const TILE_ROWS: usize = THREADS / UNITS;
/// Lanes that split the hidden inputs of one item in the recurrent product.
const K_LANES: usize = 16;
/// State words each thread has in flight while loading the hidden tile.
const LOAD_BATCH: usize = 8;

/// Four floats with 16-byte alignment, so loads and stores use one vector access.
#[derive(Clone, Copy)]
#[repr(C, align(16))]
struct Vec4([f32; 4]);

/// `a * b + c` with one rounding (`fma.rn.f32` exists on every target; cuda-oxide's intrinsic
/// asks for sm_80).
#[inline(always)]
fn fma(a: f32, b: f32, c: f32) -> f32 {
    let result: f32;
    // SAFETY: a pure register instruction.
    unsafe {
        ptx_asm!(
            "fma.rn.f32 %0, %1, %2, %3;",
            out("=f") result,
            in("f") a,
            in("f") b,
            in("f") c,
            options(register_only),
        );
    }
    result
}

/// `1 / (1 + exp(-x))`.
#[inline(always)]
fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + (-x).exp())
}

/// Publishes one hidden value with its step flag.
///
/// # Safety
///
/// `address` must point to a writable, 8-byte aligned global word.
#[inline(always)]
unsafe fn publish(address: *mut u64, value: f32, flag: u32) {
    let word = (u64::from(flag) << 32) | u64::from(value.to_bits());
    // SAFETY: the caller guarantees a valid aligned global address.
    unsafe {
        ptx_asm!(
            "st.relaxed.gpu.global.u64 [%0], %1;",
            in("l") address as u64,
            in("l") word,
        );
    }
}

/// Reads one state word with the size and address of its publication.
///
/// # Safety
///
/// `address` must point to a readable, 8-byte aligned global word.
#[inline(always)]
unsafe fn read_state(address: *const u64) -> u64 {
    let word: u64;
    // SAFETY: the caller guarantees a valid aligned global address; matching the store's size
    // keeps the value and flag single-copy atomic.
    unsafe {
        ptx_asm!(
            "ld.relaxed.gpu.global.u64 %0, [%1];",
            out("=l") word,
            in("l") address as u64,
        );
    }
    word
}

/// Whether the word carries `flag`.
#[inline(always)]
fn ready(word: u64, flag: u32) -> bool {
    (word >> 32) as u32 == flag
}

/// One cooperative launch: every step of one direction of one LSTM layer.
///
/// - `gates_x`: this direction's first projection column; row `item * steps + t` starts
///   `x_stride` floats after the previous one and holds the packed `4 · hidden` columns
///   `x · W_ihᵀ` (no bias)
/// - `weights`: `[4 · hidden, hidden]`, this direction's `W_hh` in packed rows
/// - `bias`: `[4 · hidden]`, `b_ih + b_hh` in packed order
/// - `lens`: `[batch]` valid steps per item, at most `steps`
/// - `output`: this direction's first column of the FP16 `[batch, steps, out_stride]` output
///   (the host adds `direction · hidden`); unit `u` of position `t` lands in column `u`
/// - `state`: `2 · tile_rows · hidden` zeroed words per batch tile, private to this launch
/// - `hidden`: a multiple of [`UNITS`] and of 4; `tile_rows`: even, at most [`TILE_ROWS`]
/// - `weights_shared`: nonzero to stage the block's `W_hh` rows in shared memory
/// - `direction`: 0 runs `t = s`, 1 runs `t = lens - 1 - s`
/// - `first_tile`: the batch tile of block row 0, so the host can split the tiles over several
///   launches when the device cannot hold them at once
/// - `flag_base`: larger than every flag in `state` since it was zeroed
///
/// Launch `(hidden / UNITS, tiles, 1)` blocks of [`THREADS`] threads cooperatively with
/// `4 · (16 · hidden + tile_rows · hidden + 16 · tile_rows)` bytes of dynamic shared memory, or
/// `4 · (tile_rows · hidden + 16 · tile_rows)` without `weights_shared`.
#[kernel]
#[launch_bounds(128)]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameters are its launch ABI; the host pushes them in this order"
)]
pub fn nlstm_recurrence(
    gates_x: &[f32],
    weights: &[f32],
    bias: &[f32],
    lens: &[u32],
    output: *mut u16,
    state: *mut u64,
    batch: u32,
    steps: u32,
    hidden: u32,
    x_stride: u32,
    out_stride: u32,
    direction: u32,
    first_tile: u32,
    tile_rows: u32,
    flag_base: u32,
    weights_shared: u32,
) {
    let tid = thread::threadIdx_x() as usize;
    let group = thread::blockIdx_x() as usize;
    let tile = (first_tile + thread::blockIdx_y()) as usize;
    let (batch, steps, hidden) = (batch as usize, steps as usize, hidden as usize);
    let (x_stride, out_stride) = (x_stride as usize, out_stride as usize);
    let reverse = direction != 0;
    let tile_rows = (tile_rows as usize).min(TILE_ROWS);
    let row0 = tile * tile_rows;
    let rows = batch.saturating_sub(row0).min(tile_rows);
    let slot_words = tile_rows * hidden;

    // Shared memory: this block's W_hh rows [16][hidden] when staged, the hidden tile
    // [tile_rows][hidden], the recurrent sums [tile_rows][16]; every offset is a multiple of 16
    // bytes.
    let staged = weights_shared != 0;
    let smem: *mut f32 = DynamicSharedArray::<f32>::get();
    let w_rows = smem;
    let staged_floats = if staged { COLUMNS * hidden } else { 0 };
    // SAFETY: inside the dynamic shared memory the host sizes from `hidden`, `tile_rows` and
    // `weights_shared`.
    let hidden_tile = unsafe { smem.add(staged_floats) };
    // SAFETY: as above.
    let sums = unsafe { smem.add(staged_floats + tile_rows * hidden) };
    // SAFETY: the host passes 2 · tile_rows · hidden words for every tile of this launch.
    let tile_state = unsafe { state.add(tile * 2 * slot_words) };

    let first_row = group * COLUMNS * hidden;
    // The block's rows in global memory; `weights` holds all 4 · hidden rows.
    let _ = &weights[first_row + COLUMNS * hidden - 1];
    // SAFETY: the bounds check above covers the block's 16 rows.
    let w_global = unsafe { weights.as_ptr().add(first_row) };
    let mut i = tid;
    while staged && i < COLUMNS * hidden {
        // SAFETY: `i < 16 · hidden`, the block's weight rows.
        unsafe { *w_rows.add(i) = *w_global.add(i) };
        i += THREADS;
    }
    let mut i = tid;
    while i < slot_words {
        // SAFETY: inside the hidden tile; rows past the tile's items stay zero.
        unsafe { *hidden_tile.add(i) = 0.0 };
        i += THREADS;
    }
    thread::sync_threads();

    // Product role: the four gates of the block's unit `warp`, items of parity `half`, float4
    // groups `slice, slice + 16, …`.
    let lane = tid % 32;
    let product = Product {
        unit: tid / 32,
        half: lane / K_LANES,
        slice: lane % K_LANES,
    };
    let pairs = rows.div_ceil(2);

    // Cell role: hidden unit `unit` of item `cell_row` of the tile.
    let cell_row = tid / UNITS;
    let unit = tid % UNITS;
    let active = cell_row < rows;
    let item = row0 + cell_row;
    let hidden_unit = group * UNITS + unit;
    let column = hidden_unit * GATES;
    let len = if active {
        (lens[item] as usize).min(steps)
    } else {
        0
    };
    let gate_bias = if active {
        [
            bias[column],
            bias[column + 1],
            bias[column + 2],
            bias[column + 3],
        ]
    } else {
        [0.0; GATES]
    };
    let mut cell = 0.0f32;

    let mut s = 0;
    while s < steps {
        let live = s < len;
        let t = if !live {
            s
        } else if reverse {
            len - 1 - s
        } else {
            s
        };

        // The projection does not depend on the previous step, so its load overlaps the wait.
        let mut x_gates = [0.0f32; GATES];
        if live {
            let at = (item * steps + t) * x_stride + column;
            x_gates = [gates_x[at], gates_x[at + 1], gates_x[at + 2], gates_x[at + 3]];
        }

        let mut recurrent = [0.0f32; GATES];
        if s > 0 {
            // Step `s - 1` wrote flag `flag_base + s` into parity `(s - 1) % 2`.
            // SAFETY: the slot is inside this tile's state.
            let slot = unsafe { tile_state.add(((s - 1) % 2) * slot_words) };
            load_hidden_tile(slot, hidden_tile, rows * hidden, flag_base + s as u32);
            thread::sync_threads();
            // Two inlined copies, so each reads its weights with the address space it knows.
            if staged {
                recurrent_product(w_rows, hidden_tile, sums, hidden, rows, pairs, product);
            } else {
                recurrent_product(w_global, hidden_tile, sums, hidden, rows, pairs, product);
            }
            thread::sync_threads();
            if active {
                // SAFETY: inside the sums and 16-byte aligned (`cell_row · 16 + unit · 4`).
                recurrent =
                    unsafe { *(sums.add(cell_row * COLUMNS + unit * GATES) as *const Vec4) }.0;
            }
        }

        if active {
            let mut value = 0.0f32;
            if live {
                let mut pre = [0.0f32; GATES];
                seq!(G in 0..4 {
                    pre[G] = (x_gates[G] + recurrent[G]) + gate_bias[G];
                });
                let input_gate = sigmoid(pre[0]);
                let forget_gate = sigmoid(pre[1]);
                let candidate = pre[2].tanh();
                let output_gate = sigmoid(pre[3]);
                cell = forget_gate * cell + input_gate * candidate;
                value = output_gate * cell.tanh();
            }
            // The last step has no reader.
            if s + 1 < steps {
                let word = (s % 2) * slot_words + cell_row * hidden + hidden_unit;
                // SAFETY: inside this tile's state; only this thread writes the word this step.
                unsafe { publish(tile_state.add(word), value, flag_base + s as u32 + 1) };
            }
            let at = (item * steps + t) * out_stride + hidden_unit;
            // SAFETY: `item < batch` and `t < steps`, so the index is inside this direction's
            // columns of the `[batch, steps, out_stride]` output, and only this thread writes it.
            unsafe { *output.add(at) = f16_of(value) };
        }
        s += 1;
    }
}

/// Copies the previous step's hidden vectors of the tile's items into shared memory, waiting
/// until each of the `total` words carries `flag`.
#[inline(always)]
fn load_hidden_tile(slot: *const u64, hidden_tile: *mut f32, total: usize, flag: u32) {
    let tid = thread::threadIdx_x() as usize;
    // Wait on one word per thread before reading the rest, so the first spin does not flood L2
    // while the producers still write.
    if tid < total {
        // SAFETY: `tid < total`, inside the slot.
        let mut word = unsafe { read_state(slot.add(tid)) };
        while !ready(word, flag) {
            // SAFETY: as above.
            word = unsafe { read_state(slot.add(tid)) };
        }
    }
    // Adjacent lanes read adjacent words; eight independent words per thread stay in flight.
    let mut first = tid;
    while first < total {
        let mut words = [0u64; LOAD_BATCH];
        seq!(J in 0..8 {
            let i = first + J * THREADS;
            if i < total {
                // SAFETY: `i < total`, inside the slot.
                words[J] = unsafe { read_state(slot.add(i)) };
            }
        });
        loop {
            let mut waiting = false;
            seq!(J in 0..8 {
                let i = first + J * THREADS;
                if i < total && !ready(words[J], flag) {
                    // SAFETY: as above.
                    words[J] = unsafe { read_state(slot.add(i)) };
                    waiting = true;
                }
            });
            if !waiting {
                break;
            }
        }
        seq!(J in 0..8 {
            let i = first + J * THREADS;
            if i < total {
                // SAFETY: the slot and the tile share the `[rows][hidden]` layout.
                unsafe { *hidden_tile.add(i) = f32::from_bits(words[J] as u32) };
            }
        });
        first += LOAD_BATCH * THREADS;
    }
}

/// One thread's part of the recurrent product.
#[derive(Clone, Copy)]
struct Product {
    /// The block's hidden unit whose four gates this warp computes.
    unit: usize,
    /// The item parity this half-warp takes.
    half: usize,
    /// This lane's float4 groups of hidden inputs: `slice, slice + 16, …`.
    slice: usize,
}

/// `sums[r][unit · 4 + gate] = Σ_k hidden[r][k] · W_hh[unit · 4 + gate][k]` for this warp's unit
/// and every item `r < rows`, with `w_rows` the block's 16 rows in shared or global memory.
///
/// Each lane adds its groups in input order with FMAs, then a butterfly over the 16 lanes of the
/// half-warp (offsets 8, 4, 2, 1) adds the lane sums in a fixed order. Both half-warps run
/// `pairs` iterations, so the shuffles stay converged; the odd item past `rows` reads a zero row
/// of the tile (`tile_rows` is even) and is not stored.
#[inline(always)]
fn recurrent_product(
    w_rows: *const f32,
    hidden_tile: *const f32,
    sums: *mut f32,
    hidden: usize,
    rows: usize,
    pairs: usize,
    product: Product,
) {
    let Product { unit, half, slice } = product;
    let groups = hidden / 4;
    // SAFETY: the block's packed rows `unit · 4 ..unit · 4 + 4`.
    let w_unit = unsafe { w_rows.add(unit * GATES * hidden) };
    let mut pair = 0;
    while pair < pairs {
        let row = 2 * pair + half;
        // SAFETY: `row < 2 · pairs <= tile_rows`.
        let h_row = unsafe { hidden_tile.add(row * hidden) };
        let mut acc = [0.0f32; GATES];
        let mut group = slice;
        while group < groups {
            // SAFETY: `4 · group < hidden`, 16-byte aligned (`hidden` is a multiple of 4).
            let h = unsafe { *(h_row.add(4 * group) as *const Vec4) }.0;
            seq!(G in 0..4 {
                // SAFETY: as above, in gate row `G` of the unit.
                let w = unsafe { *(w_unit.add(G * hidden + 4 * group) as *const Vec4) }.0;
                let mut a = fma(h[0], w[0], acc[G]);
                a = fma(h[1], w[1], a);
                a = fma(h[2], w[2], a);
                acc[G] = fma(h[3], w[3], a);
            });
            group += K_LANES;
        }
        seq!(G in 0..4 {
            acc[G] += warp::shuffle_xor_f32(acc[G], 8);
            acc[G] += warp::shuffle_xor_f32(acc[G], 4);
            acc[G] += warp::shuffle_xor_f32(acc[G], 2);
            acc[G] += warp::shuffle_xor_f32(acc[G], 1);
        });
        if slice == 0 && row < rows {
            // SAFETY: inside the sums, 16-byte aligned; each (row, unit) has one writer.
            unsafe { *(sums.add(row * COLUMNS + unit * GATES) as *mut Vec4) = Vec4(acc) };
        }
        pair += 1;
    }
}
