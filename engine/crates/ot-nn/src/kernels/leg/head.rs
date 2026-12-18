//! Kernel-leg cases of the `nhead` area.

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge};
use ot_whisper::parity::{ToleranceFile, compare_f32};

use crate::kernels::NnRuntime;
use crate::kernels::head::HeadKernels;
use crate::reference::head::{sigmoid, softmax};

/// Sigmoid of toxic-bert's six labels over 64 rows; softmax of the gender model's two labels,
/// of 33 and of 64 logits (one and two per lane).
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernels = HeadKernels::load(runtime)?;
    let mut rows = Vec::new();
    let x = fp16_values(64 * 6, 100, 8.0, 0.0);
    let mut x_dev = stream.clone_htod(&x)?;
    kernels.sigmoid(stream, &mut x_dev.as_view_mut())?;
    rows.push(judge(
        "nhead_sigmoid",
        "[64, 6], logits to 8".to_owned(),
        compare_f32(&stream.clone_dtoh(&x_dev)?, &sigmoid(&x))?,
        tolerances,
    )?);
    for (seed, n) in (101..).zip([2usize, 33, 64]) {
        let x = fp16_values(16 * n, seed, 8.0, 0.0);
        let mut x_dev = stream.clone_htod(&x)?;
        kernels.softmax(stream, &mut x_dev.as_view_mut(), n)?;
        rows.push(judge(
            "nhead_softmax",
            format!("[16, {n}], logits to 8"),
            compare_f32(&stream.clone_dtoh(&x_dev)?, &softmax(&x, n))?,
            tolerances,
        )?);
    }
    Ok(rows)
}
