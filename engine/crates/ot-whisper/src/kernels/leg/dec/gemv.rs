//! Kernel-leg cases of the `wdec_gemv_*` kernels against [`reference::gemv`] on turbo's decoder
//! shapes: every row count from 1 to 8 (so each variant runs full and part full), with and
//! without a bias, a reduction longer than one staging pass and a column count that leaves a
//! partial block.

use std::sync::Arc;

use cudakit::cudarc::driver::CudaStream;

use super::super::{LegError, LegRow, judge_f16, upload};
use super::fp16_uniform;
use crate::kernels::dec::{DecoderStep, Linear};
use crate::parity::{Scale, ToleranceFile};
use crate::reference::dec as reference;
use crate::reference::scale as reference_scale;

/// `(outputs, inputs, bias)` of turbo's decoder projections, cycled over the row counts: the
/// fused QKV, the MLP's two, and a vocabulary-like head without a bias whose width is not a
/// multiple of the block's 32 columns.
const SHAPES: [(usize, usize, bool); 4] = [
    (3 * 1280, 1280, true),
    (5120, 1280, true),
    (1280, 5120, true),
    (4099, 1280, false),
];

/// `(rows, seed)` of the GEMV cases: every row count from 1 to 8.
pub fn cases() -> impl Iterator<Item = (usize, u32)> {
    (1..=8).zip((70..).step_by(3))
}

/// One GEMV case's inputs: `x` `[rows][inputs]`, `w` `[outputs][inputs]`, `bias` `[outputs]`.
pub struct GemvCase {
    /// Output columns.
    pub outputs: usize,
    /// The reduction's length.
    pub inputs: usize,
    /// Whether `bias` is added.
    pub has_bias: bool,
    /// The rows.
    pub x: Vec<f32>,
    /// The weights.
    pub w: Vec<f32>,
    /// The bias.
    pub bias: Vec<f32>,
}

impl std::fmt::Debug for GemvCase {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GemvCase")
            .field("outputs", &self.outputs)
            .field("inputs", &self.inputs)
            .field("has_bias", &self.has_bias)
            .finish_non_exhaustive()
    }
}

/// The inputs of the case with `rows` rows.
#[must_use]
pub fn case(rows: usize, seed: u32) -> GemvCase {
    let (outputs, inputs, has_bias) = SHAPES[rows % SHAPES.len()];
    GemvCase {
        outputs,
        inputs,
        has_bias,
        x: fp16_uniform(rows * inputs, seed, 1.0),
        w: fp16_uniform(outputs * inputs, seed + 1, 0.05),
        bias: fp16_uniform(outputs, seed + 2, 1.0),
    }
}

/// The kernel that serves `rows` rows.
fn entry(rows: usize) -> &'static str {
    match rows {
        1 => "wdec_gemv_1",
        2 => "wdec_gemv_2",
        3 | 4 => "wdec_gemv_4",
        _ => "wdec_gemv_8",
    }
}

/// Every row count from 1 to 8.
///
/// # Errors
///
/// A device error.
pub(super) fn rows(
    step: &DecoderStep,
    stream: &Arc<CudaStream>,
    tolerances: &ToleranceFile,
    out: &mut Vec<LegRow>,
) -> Result<(), LegError> {
    for (rows, seed) in cases() {
        let GemvCase {
            outputs,
            inputs,
            has_bias,
            x,
            w,
            bias,
        } = case(rows, seed);
        let want = reference::gemv(&x, inputs, &w, has_bias.then_some(bias.as_slice()));
        let (x_dev, w_dev, bias_dev) = (
            upload(stream, &x)?,
            upload(stream, &w)?,
            upload(stream, &bias)?,
        );
        let (w_view, bias_view) = (w_dev.as_view(), bias_dev.as_view());
        let linear = Linear {
            w: &w_view,
            bias: has_bias.then_some(&bias_view),
            outputs,
            inputs,
        };
        let mut y = stream.alloc_zeros::<u16>(rows * outputs)?;
        step.gemv(stream, &x_dev.as_view(), &linear, &mut y.as_view_mut())?;
        let scale = reference_scale::gemv(&x, inputs, &w, has_bias.then_some(bias.as_slice()));
        out.push(judge_f16(
            entry(rows),
            format!(
                "{rows} rows, [{outputs}, {inputs}], {}",
                if has_bias { "bias" } else { "no bias" }
            ),
            (&stream.clone_dtoh(&y)?, &want),
            Scale::PerElement(&scale),
            tolerances,
        )?);
    }
    Ok(())
}
