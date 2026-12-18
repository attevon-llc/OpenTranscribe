//! Kernel-leg cases of the `wattn` area.

use std::sync::Arc;

use cudakit::Library;

use super::{LegError, LegRow, fp16_values, judge_f16, upload};
use crate::cuda::unfused::{Planner, UnfusedAttention};
use crate::kernels::WhisperRuntime;
use crate::kernels::attn::EncoderAttention;
use crate::kernels::enc::EncoderGlue;
use crate::parity::{Scale, ToleranceFile};
use crate::reference::attn::{EncAttention, plain};

/// `wattn_enc_flash_f16` against [`plain`] (class *fused*): turbo's width over two full windows
/// at mimizuku's four warps, and a short window with a partial last key tile and query tile at
/// every warp count the launcher allows a power of two of.
///
/// # Errors
///
/// A device error, including an sm_75 device, where the area does not load.
pub(crate) fn rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let cases = [
        (
            EncAttention {
                batch: 2,
                frames: 1500,
                d: 1280,
            },
            4,
            3.0,
        ),
        (
            EncAttention {
                batch: 3,
                frames: 100,
                d: 128,
            },
            1,
            6.0,
        ),
        (
            EncAttention {
                batch: 3,
                frames: 100,
                d: 128,
            },
            2,
            6.0,
        ),
        (
            EncAttention {
                batch: 3,
                frames: 100,
                d: 128,
            },
            4,
            6.0,
        ),
        (
            EncAttention {
                batch: 3,
                frames: 100,
                d: 128,
            },
            8,
            6.0,
        ),
    ];
    let mut rows = Vec::new();
    for (seed, (shape, warps, scale)) in (20..).zip(cases) {
        let attention = EncoderAttention::load(runtime, warps)?;
        let qkv = fp16_values(shape.batch * shape.frames * 3 * shape.d, seed, scale, 0.0);
        let qkv_dev = upload(stream, &qkv)?;
        let mut out = stream.alloc_zeros::<u16>(shape.batch * shape.frames * shape.d)?;
        attention.launch(stream, &qkv_dev.as_view(), &mut out.as_view_mut(), shape)?;
        let case = format!(
            "{} x [{}, {}], {warps} warps, inputs to {scale}",
            shape.batch, shape.frames, shape.d
        );
        rows.push(judge_f16(
            "wattn_enc_flash_f16",
            case,
            (&stream.clone_dtoh(&out)?, &plain(&qkv, shape)),
            Scale::Plain,
            tolerances,
        )?);
    }
    Ok(rows)
}

/// The unfused encoder attention of the sm_75 tier (`wenc_softmax_rows` between two cuBLASLt
/// products, `crate::cuda::unfused`) against [`plain`] (class *fused*, as the fused kernel):
/// turbo's width over two full windows, and a short window of two heads. Runs on any tier.
///
/// # Errors
///
/// A device error.
pub(crate) fn unfused_rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let gpu = runtime.gpu();
    // The products are cuBLASLt's, which a runtime loads only when asked; the production path
    // asks in `DeviceModel::with_options` before it plans any product.
    gpu.prepare(Library::CublasLt)?;
    let glue = EncoderGlue::load(runtime)?;
    let plan = |spec| gpu.matmul_plan(spec).map(Arc::new);
    let cases = [
        (
            EncAttention {
                batch: 2,
                frames: 1500,
                d: 1280,
            },
            3.0,
        ),
        (
            EncAttention {
                batch: 3,
                frames: 100,
                d: 128,
            },
            6.0,
        ),
    ];
    let mut rows = Vec::new();
    for (seed, (shape, scale)) in (40..).zip(cases) {
        let mut attention = UnfusedAttention::new(stream, shape.frames)?;
        let qkv = fp16_values(shape.batch * shape.frames * 3 * shape.d, seed, scale, 0.0);
        let qkv_dev = upload(stream, &qkv)?;
        let mut out = stream.alloc_zeros::<u16>(shape.batch * shape.frames * shape.d)?;
        attention.run(
            (gpu, &glue, &plan as Planner<'_>),
            &qkv_dev.as_view(),
            &mut out.as_view_mut(),
            shape,
        )?;
        let case = format!(
            "{} x [{}, {}], inputs to {scale}",
            shape.batch, shape.frames, shape.d
        );
        rows.push(judge_f16(
            "wenc_softmax_rows",
            case,
            (&stream.clone_dtoh(&out)?, &plain(&qkv, shape)),
            Scale::Plain,
            tolerances,
        )?);
    }
    Ok(rows)
}
