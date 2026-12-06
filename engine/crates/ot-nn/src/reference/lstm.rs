//! Host references of the `nlstm` area: `torch.nn.LSTM(bidirectional=True, batch_first=True)` over
//! `pack_padded_sequence` lengths, as GLiNER's `LstmSeq2SeqEncoder` runs it (gliner 0.2.30
//! `modeling/layers.py`), and the kernel's own boundary (packed gates in, one direction out).
//!
//! PyTorch semantics (`torch.nn.LSTM` docs, 2.11): the gate rows of `weight_ih_l0` and
//! `weight_hh_l0` are `(W_ii|W_if|W_ig|W_io)`, so gates `i, f, g, o` in that order;
//! `i = σ(x W_iiᵀ + b_ii + h W_hiᵀ + b_hi)`, likewise `f` and `o`, `g = tanh(…)`,
//! `c' = f c + i g`, `h' = o tanh(c')`, with `h_0 = c_0 = 0`. Packed sequences run item `b` for
//! `lens[b]` steps, the reverse direction from position `lens[b] - 1` down to 0, and
//! `pad_packed_sequence` fills the positions past the length with zero.
//!
//! [`bilstm`] works from PyTorch's layout in `f64`; [`pack_rows`], [`pack_bias`],
//! [`input_projection`] and [`recurrence`] are the device's layout (packed rows `unit · 4 + gate`)
//! and the kernel's boundary, so a packing defect shows as a difference between the two paths.
//! Outputs are `f32`; the kernel rounds them once to FP16.

/// Gates per hidden unit, in PyTorch's order `i, f, g, o`.
pub const GATES: usize = 4;

/// The shape of one bidirectional layer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LstmShape {
    /// Items.
    pub batch: usize,
    /// Padded steps per item (the longest length).
    pub steps: usize,
    /// Input width `D`.
    pub input: usize,
    /// Hidden width `H` per direction.
    pub hidden: usize,
}

/// The direction of one recurrence.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Direction {
    /// `t = 0 ..len`.
    Forward,
    /// `t = len - 1` down to 0.
    Reverse,
}

impl Direction {
    /// Both, in output column order.
    pub const BOTH: [Self; 2] = [Self::Forward, Self::Reverse];

    /// The position of step `s` of an item of length `len` (`s < len`).
    #[must_use]
    pub fn position(self, s: usize, len: usize) -> usize {
        match self {
            Self::Forward => s,
            Self::Reverse => len - 1 - s,
        }
    }

    /// 0 or 1: the kernel's `direction` argument and the output column block.
    #[must_use]
    pub fn index(self) -> usize {
        match self {
            Self::Forward => 0,
            Self::Reverse => 1,
        }
    }
}

/// One direction's parameters in PyTorch's layout.
#[derive(Debug, Clone, Copy)]
pub struct Weights<'a> {
    /// `weight_ih_l0`: `[4H, D]`.
    pub w_ih: &'a [f32],
    /// `weight_hh_l0`: `[4H, H]`.
    pub w_hh: &'a [f32],
    /// `bias_ih_l0`: `[4H]`.
    pub b_ih: &'a [f32],
    /// `bias_hh_l0`: `[4H]`.
    pub b_hh: &'a [f32],
}

fn sigmoid(x: f64) -> f64 {
    1.0 / (1.0 + (-x).exp())
}

/// One LSTM cell step in `f64` from the four pre-activations `i, f, g, o`; returns `h'` and
/// updates `cell`.
fn cell_step(pre: [f64; GATES], cell: &mut f64) -> f64 {
    let (i, f, g, o) = (
        sigmoid(pre[0]),
        sigmoid(pre[1]),
        pre[2].tanh(),
        sigmoid(pre[3]),
    );
    *cell = f * *cell + i * g;
    o * cell.tanh()
}

/// The layer's output `[batch][steps][2H]` (forward units, then reverse units) for FP32 inputs
/// `x` `[batch][steps][D]`, in `f64` from PyTorch's layout; zero past each item's length.
#[must_use]
pub fn bilstm(
    x: &[f32],
    lens: &[u32],
    shape: LstmShape,
    forward: Weights<'_>,
    reverse: Weights<'_>,
) -> Vec<f32> {
    let LstmShape {
        batch,
        steps,
        input,
        hidden,
    } = shape;
    let mut out = vec![0.0f32; batch * steps * 2 * hidden];
    for (direction, weights) in Direction::BOTH.into_iter().zip([forward, reverse]) {
        for (b, len) in lens.iter().enumerate().take(batch) {
            let len = (*len as usize).min(steps);
            let mut h = vec![0.0f64; hidden];
            let mut c = vec![0.0f64; hidden];
            for s in 0..len {
                let t = direction.position(s, len);
                let xt = &x[(b * steps + t) * input..][..input];
                let mut next = vec![0.0f64; hidden];
                for (u, value) in next.iter_mut().enumerate() {
                    let mut pre = [0.0f64; GATES];
                    for (g, p) in pre.iter_mut().enumerate() {
                        let row = g * hidden + u;
                        let wx: f64 = weights.w_ih[row * input..][..input]
                            .iter()
                            .zip(xt)
                            .map(|(w, v)| f64::from(*w) * f64::from(*v))
                            .sum();
                        let wh: f64 = weights.w_hh[row * hidden..][..hidden]
                            .iter()
                            .zip(&h)
                            .map(|(w, v)| f64::from(*w) * v)
                            .sum();
                        *p = wx + f64::from(weights.b_ih[row]) + wh + f64::from(weights.b_hh[row]);
                    }
                    *value = cell_step(pre, &mut c[u]);
                }
                h = next;
                let at = (b * steps + t) * 2 * hidden + direction.index() * hidden;
                for (o, v) in out[at..at + hidden].iter_mut().zip(&h) {
                    *o = *v as f32;
                }
            }
        }
    }
    out
}

/// PyTorch's gate-major rows `[4H, cols]` (`g · H + u`) as packed rows `u · 4 + g`.
#[must_use]
pub fn pack_rows(torch: &[f32], hidden: usize, cols: usize) -> Vec<f32> {
    let mut packed = Vec::with_capacity(torch.len());
    for u in 0..hidden {
        for g in 0..GATES {
            let row = g * hidden + u;
            packed.extend_from_slice(&torch[row * cols..(row + 1) * cols]);
        }
    }
    packed
}

/// `b_ih + b_hh` in FP32, in packed order: the kernel's bias.
#[must_use]
pub fn pack_bias(b_ih: &[f32], b_hh: &[f32], hidden: usize) -> Vec<f32> {
    let mut packed = Vec::with_capacity(GATES * hidden);
    for u in 0..hidden {
        for g in 0..GATES {
            let row = g * hidden + u;
            packed.push(b_ih[row] + b_hh[row]);
        }
    }
    packed
}

/// `x · W_ihᵀ` for packed `w_ih` `[4H, D]`: `[rows][4H]` in `f64`, rounded to FP32 as the plan's
/// FP32 output stores it.
#[must_use]
pub fn input_projection(x: &[f32], w_ih: &[f32], rows: usize, input: usize) -> Vec<f32> {
    let columns = w_ih.len() / input.max(1);
    let mut out = Vec::with_capacity(rows * columns);
    for xr in x.chunks_exact(input).take(rows) {
        for w in w_ih.chunks_exact(input) {
            let dot: f64 = xr
                .iter()
                .zip(w)
                .map(|(a, b)| f64::from(*a) * f64::from(*b))
                .sum();
            out.push(dot as f32);
        }
    }
    out
}

/// The packed inputs of one direction's recurrence: the kernel's arguments.
#[derive(Debug, Clone, Copy)]
pub struct Packed<'a> {
    /// The projection: row `item · steps + t` starts at `(item · steps + t) · stride` and holds
    /// the `4H` packed columns.
    pub gates: &'a [f32],
    /// The row stride of `gates`.
    pub stride: usize,
    /// `W_hh` in packed rows, `[4H, H]`.
    pub w_hh: &'a [f32],
    /// [`pack_bias`].
    pub bias: &'a [f32],
}

/// `nlstm_recurrence`: one direction `[batch][steps][H]` from packed inputs, in `f64`, FP32 out,
/// zero past each item's length.
#[must_use]
pub fn recurrence(
    packed: Packed<'_>,
    lens: &[u32],
    shape: LstmShape,
    direction: Direction,
) -> Vec<f32> {
    let LstmShape {
        batch,
        steps,
        hidden,
        ..
    } = shape;
    let mut out = vec![0.0f32; batch * steps * hidden];
    for (b, len) in lens.iter().enumerate().take(batch) {
        let len = (*len as usize).min(steps);
        let mut h = vec![0.0f64; hidden];
        let mut c = vec![0.0f64; hidden];
        for s in 0..len {
            let t = direction.position(s, len);
            let gx = &packed.gates[(b * steps + t) * packed.stride..][..GATES * hidden];
            let mut next = vec![0.0f64; hidden];
            for (u, value) in next.iter_mut().enumerate() {
                let mut pre = [0.0f64; GATES];
                for (g, p) in pre.iter_mut().enumerate() {
                    let col = u * GATES + g;
                    let wh: f64 = packed.w_hh[col * hidden..][..hidden]
                        .iter()
                        .zip(&h)
                        .map(|(w, v)| f64::from(*w) * v)
                        .sum();
                    *p = f64::from(gx[col]) + wh + f64::from(packed.bias[col]);
                }
                *value = cell_step(pre, &mut c[u]);
            }
            h = next;
            let at = (b * steps + t) * hidden;
            for (o, v) in out[at..at + hidden].iter_mut().zip(&h) {
                *o = *v as f32;
            }
        }
    }
    out
}

/// Deterministic values in `[-bound, bound]`, the same in Rust and in
/// `scripts/encoder_oracle/lstm_refs.py`: a 32-bit integer hash of `(index, seed)` mapped to
/// `(2u - 1) · bound` in `f64`, rounded once to FP32. Lets the fixture check a width-384 layer
/// against PyTorch without storing its weights.
#[must_use]
pub fn synthetic(len: usize, seed: u32, bound: f64) -> Vec<f32> {
    (0..len)
        .map(|i| {
            let mut z = (i as u32)
                .wrapping_mul(0x9E37_79B1)
                .wrapping_add(seed.wrapping_mul(0x85EB_CA77))
                .wrapping_add(0x1656_67B1);
            z ^= z >> 15;
            z = z.wrapping_mul(0x2C1B_3C6D);
            z ^= z >> 12;
            z = z.wrapping_mul(0x297A_2D39);
            z ^= z >> 15;
            let u = f64::from(z) / 4_294_967_296.0;
            ((2.0 * u - 1.0) * bound) as f32
        })
        .collect()
}

/// One direction's parameters, owned.
#[derive(Debug, Clone, PartialEq)]
pub struct OwnedWeights {
    /// `[4H, D]`.
    pub w_ih: Vec<f32>,
    /// `[4H, H]`.
    pub w_hh: Vec<f32>,
    /// `[4H]`.
    pub b_ih: Vec<f32>,
    /// `[4H]`.
    pub b_hh: Vec<f32>,
}

impl OwnedWeights {
    /// [`synthetic`] parameters for direction `direction` from `seed`, at GLiNER's scale (its
    /// trained LSTM keeps every weight within 0.11 and the biases within 0.07) with recurrent
    /// weights and biases a little larger, so the recurrence and the biases weigh in every
    /// output: `W_ih` within `1.6 / sqrt(D)`, `W_hh` within `2 / sqrt(H)`, biases within 0.25.
    #[must_use]
    pub fn synthetic(input: usize, hidden: usize, seed: u32, direction: Direction) -> Self {
        let rows = GATES * hidden;
        let base = seed.wrapping_add(16 * direction.index() as u32);
        Self {
            w_ih: synthetic(rows * input, base, 1.6 / (input as f64).sqrt()),
            w_hh: synthetic(
                rows * hidden,
                base.wrapping_add(1),
                2.0 / (hidden as f64).sqrt(),
            ),
            b_ih: synthetic(rows, base.wrapping_add(2), 0.25),
            b_hh: synthetic(rows, base.wrapping_add(3), 0.25),
        }
    }

    /// Borrowed.
    #[must_use]
    pub fn view(&self) -> Weights<'_> {
        Weights {
            w_ih: &self.w_ih,
            w_hh: &self.w_hh,
            b_ih: &self.b_ih,
            b_hh: &self.b_hh,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Direction, GATES, LstmShape, OwnedWeights, Packed, bilstm, input_projection};
    use super::{pack_bias, pack_rows, recurrence, synthetic};

    #[test]
    fn packing_puts_the_four_gates_of_a_unit_side_by_side() {
        let hidden = 3;
        // Row r of the PyTorch layout holds the value r.
        let torch: Vec<f32> = (0..GATES * hidden).map(|r| r as f32).collect();
        let packed = pack_rows(&torch, hidden, 1);
        assert_eq!(
            packed,
            [0.0, 3.0, 6.0, 9.0, 1.0, 4.0, 7.0, 10.0, 2.0, 5.0, 8.0, 11.0]
        );
    }

    #[test]
    fn the_packed_path_is_the_pytorch_layout_path() {
        let shape = LstmShape {
            batch: 3,
            steps: 7,
            input: 10,
            hidden: 8,
        };
        let lens = [7u32, 4, 1];
        let x = synthetic(shape.batch * shape.steps * shape.input, 5, 1.0);
        let weights = Direction::BOTH.map(|d| OwnedWeights::synthetic(10, 8, 40, d));
        let want = bilstm(&x, &lens, shape, weights[0].view(), weights[1].view());
        for direction in Direction::BOTH {
            let w = &weights[direction.index()];
            let gates = input_projection(
                &x,
                &pack_rows(&w.w_ih, 8, 10),
                shape.batch * shape.steps,
                10,
            );
            let w_hh = pack_rows(&w.w_hh, 8, 8);
            let bias = pack_bias(&w.b_ih, &w.b_hh, 8);
            let packed = Packed {
                gates: &gates,
                stride: GATES * 8,
                w_hh: &w_hh,
                bias: &bias,
            };
            let got = recurrence(packed, &lens, shape, direction);
            for (row, chunk) in got.chunks_exact(8).enumerate() {
                let at = row * 16 + direction.index() * 8;
                for (a, b) in chunk.iter().zip(&want[at..at + 8]) {
                    assert!((a - b).abs() < 1e-6, "{direction:?} row {row}: {a} vs {b}");
                }
            }
        }
        // Positions past an item's length are zero in both directions.
        assert!(want[(7 + 4) * 16..14 * 16].iter().all(|v| *v == 0.0));
    }

    #[test]
    fn synthetic_values_are_inside_the_bound_and_seeded() {
        let a = synthetic(1000, 3, 0.5);
        assert!(a.iter().all(|v| v.abs() <= 0.5));
        assert_ne!(a, synthetic(1000, 4, 0.5));
        assert_eq!(a, synthetic(1000, 3, 0.5));
    }
}
