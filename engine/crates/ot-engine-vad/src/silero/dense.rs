//! Silero's weights in the GPU scan's layout (`docs/design/v080_gpu_silero_vad_plan.md`,
//! section 4): each convolution as one dense product over a whole window, the LSTM's input gates
//! and recurrent weights in the packed unit-major rows `nlstm_recurrence_head` reads, and the
//! speech head.
//!
//! A window's convolution is linear in its whole input, so conv `i` is `ReLU(x · Dᵢᵀ + bᵢ)` with
//! `x` the window's `[steps · in channels]` row and `Dᵢ` `[out steps · out channels, steps · in
//! channels]`: tap `t` of output step `s` reads input step `s · stride + t - 1`, and the entries a
//! tap would read from the padding stay zero. Each product then has one shape for every window,
//! which cuBLASLt runs with the bias and the ReLU in its epilogue. The zeros add nothing to a sum,
//! so a row differs from the unfolded convolution by FP32 summation order only.

use ot_nn::reference::lstm::pack_rows;

use super::{Conv, GATES, HIDDEN, KERNEL, STFT_FRAMES, TILE, Weights};

/// One convolution as a dense per-window product.
#[derive(Debug, Clone)]
pub(super) struct DenseConv {
    /// `steps · in channels`.
    pub(super) inputs: usize,
    /// `out steps · out channels`.
    pub(super) outputs: usize,
    /// `[outputs, inputs]`, a `Linear` weight.
    pub(super) weight: Vec<f32>,
    /// `[outputs]`: the channel bias repeated per output step.
    pub(super) bias: Vec<f32>,
}

/// Every weight of the GPU scan.
#[derive(Debug, Clone)]
pub(super) struct DenseSilero {
    pub(super) convs: [DenseConv; 4],
    /// `[GATES, HIDDEN]` packed rows (`unit · 4 + gate`): the input-gate product's weight.
    pub(super) input_gates: Vec<f32>,
    /// `[GATES]` packed: `b_ih + b_hh`, the input-gate product's bias.
    pub(super) gate_bias: Vec<f32>,
    /// `[GATES, HIDDEN]` packed rows: `W_hh`.
    pub(super) recurrent: Vec<f32>,
    /// `[HIDDEN]`.
    pub(super) head: Vec<f32>,
    pub(super) head_bias: f32,
}

impl Conv {
    /// This convolution over `steps` input steps as a dense per-window product, and its output
    /// steps.
    fn dense(&self, steps: usize) -> (DenseConv, usize) {
        let out_steps = (steps + 2 - KERNEL) / self.stride + 1;
        let (inputs, outputs) = (steps * self.inputs, out_steps * self.outputs);
        let mut weight = vec![0.0; outputs * inputs];
        for out_step in 0..out_steps {
            for tap in 0..KERNEL {
                let Some(step) = (out_step * self.stride + tap).checked_sub(1) else {
                    continue;
                };
                if step >= steps {
                    continue;
                }
                for out in 0..self.outputs {
                    let row = (out_step * self.outputs + out) * inputs + step * self.inputs;
                    let taps = &self.weight[(out * KERNEL + tap) * self.inputs..][..self.inputs];
                    weight[row..row + self.inputs].copy_from_slice(taps);
                }
            }
        }
        let bias = (0..out_steps)
            .flat_map(|_| self.bias.iter().copied())
            .collect();
        let dense = DenseConv {
            inputs,
            outputs,
            weight,
            bias,
        };
        (dense, out_steps)
    }
}

impl Weights {
    /// `W_hh` in PyTorch's rows `[GATES, HIDDEN]`, from its tiles.
    pub(super) fn recurrent_rows(&self) -> Vec<f32> {
        let mut rows = vec![0.0; GATES * HIDDEN];
        for gate in 0..GATES {
            for unit in 0..HIDDEN {
                rows[gate * HIDDEN + unit] =
                    self.recurrent_tiles[((gate / TILE) * HIDDEN + unit) * TILE + gate % TILE];
            }
        }
        rows
    }

    /// The GPU scan's layout of these weights.
    pub(super) fn dense(&self) -> DenseSilero {
        let mut steps = STFT_FRAMES;
        let convs = std::array::from_fn(|i| {
            let (dense, out_steps) = self.convs[i].dense(steps);
            steps = out_steps;
            dense
        });
        DenseSilero {
            convs,
            input_gates: pack_rows(&self.input_gates, HIDDEN, HIDDEN),
            gate_bias: pack_rows(&self.gate_bias, HIDDEN, 1),
            recurrent: pack_rows(&self.recurrent_rows(), HIDDEN, HIDDEN),
            head: self.head.clone(),
            head_bias: self.head_bias,
        }
    }
}

impl DenseSilero {
    /// The packed input gates (`x · W_ihᵀ + b_ih + b_hh`) of `rows` windows from their STFT
    /// magnitudes `[rows, STFT_FRAMES · BINS]`, on the host with the GPU scan's products: the
    /// host check of the dense layout.
    #[cfg(test)]
    pub(super) fn input_gates_host(&self, stft: &[f32], rows: usize) -> Vec<f32> {
        let linear = |x: &[f32], w: &[f32], bias: &[f32], relu: bool| -> Vec<f32> {
            let outputs = bias.len();
            let mut out = vec![0.0; rows * outputs];
            super::matmul_t(x, w, &mut out, (rows, x.len() / rows, outputs))
                .unwrap_or_else(|e| panic!("dense product: {e}"));
            for values in out.chunks_exact_mut(outputs) {
                for (v, b) in values.iter_mut().zip(bias) {
                    *v += b;
                    if relu {
                        *v = v.max(0.0);
                    }
                }
            }
            out
        };
        let mut x = stft.to_vec();
        for conv in &self.convs {
            x = linear(&x, &conv.weight, &conv.bias, true);
        }
        linear(&x, &self.input_gates, &self.gate_bias, false)
    }
}

#[cfg(test)]
mod tests {
    use super::super::CONVS;
    use super::super::synthetic::{Lcg, synthetic_onnx};
    use super::super::{BINS, GATES, HIDDEN, STFT_FRAMES, Weights, weights};

    /// The shapes the plan names for the four products (section 4).
    const DENSE_WIDTHS: [(usize, usize); 4] = [(516, 512), (512, 128), (128, 64), (64, 128)];

    fn weights() -> Weights {
        Weights::read(&weights::initializers(&synthetic_onnx(None)).unwrap()).unwrap()
    }

    #[test]
    fn the_dense_convolutions_have_the_planned_widths() {
        let dense = weights().dense();
        let widths: Vec<_> = dense.convs.iter().map(|c| (c.inputs, c.outputs)).collect();
        assert_eq!(widths, DENSE_WIDTHS);
        assert_eq!(CONVS[0].0 * STFT_FRAMES, DENSE_WIDTHS[0].0);
        assert_eq!(dense.input_gates.len(), GATES * HIDDEN);
    }

    #[test]
    fn the_dense_products_are_the_unfolded_convolutions_and_the_packed_gates() {
        // The same windows through the CPU port's encoder (unfolded convolutions, gate-major
        // gates) and through the dense layout: equal up to FP32 summation order, once the packed
        // columns are put back in PyTorch's order.
        let w = weights();
        let rows = 37;
        let mut rng = Lcg(19);
        let stft: Vec<f32> = (0..rows * STFT_FRAMES * BINS)
            .map(|_| rng.next().abs() * 4.0)
            .collect();
        let mut features = stft.clone();
        let mut steps = STFT_FRAMES;
        for conv in &w.convs {
            (features, steps) = conv.forward(&features, rows, steps).unwrap();
        }
        let mut want = vec![0.0; rows * GATES];
        super::super::matmul_t(&features, &w.input_gates, &mut want, (rows, HIDDEN, GATES))
            .unwrap();
        for row in want.chunks_exact_mut(GATES) {
            for (g, b) in row.iter_mut().zip(&w.gate_bias) {
                *g += b;
            }
        }
        let got = w.dense().input_gates_host(&stft, rows);
        let mut worst = 0.0f32;
        for (packed, torch) in got.chunks_exact(GATES).zip(want.chunks_exact(GATES)) {
            for unit in 0..HIDDEN {
                for gate in 0..4 {
                    let (a, b) = (packed[unit * 4 + gate], torch[gate * HIDDEN + unit]);
                    worst = worst.max((a - b).abs() / b.abs().max(1.0));
                }
            }
        }
        assert!(worst < 1e-5, "dense layout off by {worst} (relative)");
    }

    #[test]
    fn the_packed_recurrent_rows_are_the_tiles() {
        let w = weights();
        let rows = w.recurrent_rows();
        let dense = w.dense();
        // Packed row `unit · 4 + gate` is PyTorch row `gate · HIDDEN + unit`.
        for unit in [0, 5, HIDDEN - 1] {
            for gate in 0..4 {
                assert_eq!(
                    dense.recurrent[(unit * 4 + gate) * HIDDEN..][..HIDDEN],
                    rows[(gate * HIDDEN + unit) * HIDDEN..][..HIDDEN]
                );
            }
        }
    }
}
