//! The encoder's batch classes and GEMM shapes (plan section 5.6).
//!
//! The device encoder captures one CUDA graph per batch class and builds one cuBLASLt
//! `MatmulPlan` per distinct GEMM shape through a `MatmulCache` (cudakit guide sections 5 and
//! 6: run once eagerly so every shape is planned, then capture). [`gemms`] lists those shapes
//! for a class, so the plans a model needs are known before anything is captured, and the
//! cost model of plan section 2.5 is computed from the same list.

use crate::manifest::Dims;

/// Window counts the encoder captures a graph for. A batch is padded up to the next class,
/// and the preferred batch sizes of the scheduler equal these (master plan section 3.11.3).
pub const BATCH_CLASSES: [usize; 5] = [1, 2, 4, 8, 16];

/// The smallest class that holds `windows`, or `None` above the largest (split the batch).
#[must_use]
pub fn batch_class(windows: usize) -> Option<usize> {
    BATCH_CLASSES.iter().copied().find(|c| *c >= windows.max(1))
}

/// One GEMM of the encoder: `rows × outputs` from `inputs`, as `Matmul::linear(rows, outputs,
/// inputs, Operands::F16)`, run `count` times per pass with the same shape.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Gemm {
    /// What it computes; the weight it reads is [`crate::layout`]'s name for it.
    pub name: &'static str,
    /// Output rows (frames across the batch).
    pub rows: usize,
    /// Output columns.
    pub outputs: usize,
    /// Reduction length.
    pub inputs: usize,
    /// Times it runs per encoder pass.
    pub count: usize,
}

impl Gemm {
    /// Floating-point operations of every run of it.
    #[must_use]
    pub fn flops(&self) -> u64 {
        2 * (self.rows * self.outputs * self.inputs * self.count) as u64
    }
}

/// The encoder GEMMs of one pass over `batch` windows, plus the cross K/V projections of every
/// decoder layer (they run on the encoder output before the window is admitted).
#[must_use]
pub fn gemms(dims: &Dims, batch: usize) -> Vec<Gemm> {
    let (d, frames, positions) = (dims.d_model, dims.input_frames(), dims.max_source_positions);
    let layers = dims.encoder_layers;
    let rows = batch * positions;
    vec![
        Gemm {
            name: "conv1",
            rows: batch * frames,
            outputs: d,
            inputs: 3 * dims.num_mel_bins,
            count: 1,
        },
        Gemm {
            name: "conv2",
            rows,
            outputs: d,
            inputs: 3 * d,
            count: 1,
        },
        Gemm {
            name: "qkv",
            rows,
            outputs: 3 * d,
            inputs: d,
            count: layers,
        },
        Gemm {
            name: "out",
            rows,
            outputs: d,
            inputs: d,
            count: layers,
        },
        Gemm {
            name: "fc1",
            rows,
            outputs: dims.encoder_ffn_dim,
            inputs: d,
            count: layers,
        },
        Gemm {
            name: "fc2",
            rows,
            outputs: d,
            inputs: dims.encoder_ffn_dim,
            count: layers,
        },
        Gemm {
            name: "xkv",
            rows,
            outputs: 2 * d,
            inputs: d,
            count: dims.decoder_layers,
        },
    ]
}

/// Attention FLOPs of one encoder pass (scores and probabilities times values, every head).
#[must_use]
pub fn attention_flops(dims: &Dims, batch: usize) -> u64 {
    let p = dims.max_source_positions as u64;
    2 * 2 * p * p * (dims.d_model * dims.encoder_layers * batch) as u64
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turbo() -> Dims {
        Dims {
            num_mel_bins: 128,
            max_source_positions: 1500,
            max_target_positions: 448,
            d_model: 1280,
            encoder_layers: 32,
            decoder_layers: 4,
            encoder_attention_heads: 20,
            decoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_ffn_dim: 5120,
            vocab_size: 51866,
        }
    }

    #[test]
    fn batches_round_up_to_a_captured_class() {
        assert_eq!(batch_class(0), Some(1));
        assert_eq!(batch_class(3), Some(4));
        assert_eq!(batch_class(8), Some(8));
        assert_eq!(batch_class(17), None);
    }

    #[test]
    fn a_turbo_window_costs_the_planned_2_3_tflop() {
        let dims = turbo();
        let total: u64 =
            gemms(&dims, 1).iter().map(Gemm::flops).sum::<u64>() + attention_flops(&dims, 1);
        // plan 2.5: "2.3 TFLOP" per window.
        assert!((2.2e12..2.4e12).contains(&(total as f64)), "{total}");
        let conv1 = gemms(&dims, 8)[0];
        assert_eq!(
            (conv1.rows, conv1.outputs, conv1.inputs),
            (24_000, 1280, 384)
        );
    }
}
