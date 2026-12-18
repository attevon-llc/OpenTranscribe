//! Kernel-leg cases of the `npool` area.

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile, compare_f32};

use crate::kernels::NnRuntime;
use crate::kernels::pool::PoolKernels;
use crate::reference::pool::{cls_tanh, l2norm, mean};

/// Mean pooling of a MiniLM batch (`[4 · 128, 384]`, lengths 128, 77, 1, 0) and of wav2vec2's
/// projected frames (`[999, 256]`); the pooler's tanh over `[16, 768]`; L2 normalisation of the
/// pooled rows (an empty item's is a zero row).
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernels = PoolKernels::load(runtime)?;
    let mut rows = Vec::new();
    for (seed, (seq, d, lens)) in
        (90..).zip([(128, 384, vec![128u32, 77, 1, 0]), (999, 256, vec![999u32])])
    {
        let x = fp16_values(lens.len() * seq * d, seed, 1.0, 0.2);
        let x_dev = upload(stream, &x)?;
        let lens_dev = stream.clone_htod(&lens)?;
        let mut out = stream.alloc_zeros::<f32>(lens.len() * d)?;
        kernels.mean(
            stream,
            (&x_dev.as_view(), &lens_dev.as_view()),
            &mut out.as_view_mut(),
            (seq, d),
        )?;
        let want = mean(&x, &lens, seq, d);
        let got = stream.clone_dtoh(&out)?;
        rows.push(judge(
            "npool_mean",
            format!("[{} x {seq}, {d}], lengths {lens:?}", lens.len()),
            compare_f32(&got, &want)?,
            tolerances,
        )?);
        let mut rows_dev = stream.clone_htod(&got)?;
        kernels.l2norm(stream, &mut rows_dev.as_view_mut(), d)?;
        rows.push(judge(
            "npool_l2norm",
            format!("the pooled rows [{}, {d}], lengths {lens:?}", lens.len()),
            compare_f32(&stream.clone_dtoh(&rows_dev)?, &l2norm(&got, d))?,
            tolerances,
        )?);
    }
    let x = fp16_values(16 * 768, 95, 3.0, 0.0);
    let mut x_dev = upload(stream, &x)?;
    kernels.cls_tanh(stream, &mut x_dev.as_view_mut())?;
    rows.push(judge_f16(
        "npool_cls_tanh",
        "[16, 768], inputs to 3".to_owned(),
        (&stream.clone_dtoh(&x_dev)?, &cls_tanh(&x)),
        Scale::Plain,
        tolerances,
    )?);
    Ok(rows)
}
