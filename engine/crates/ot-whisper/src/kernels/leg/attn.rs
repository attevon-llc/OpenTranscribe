//! Kernel-leg cases of the `wattn` area.

use super::{LegError, LegRow, fp16_values, judge_f16, upload};
use crate::kernels::WhisperRuntime;
use crate::kernels::attn::EncoderAttention;
use crate::parity::{Scale, ToleranceFile};
use crate::reference::attn::{EncAttention, plain};

/// `wattn_enc_flash_f16` against [`plain`] (class *fused*): turbo's width over two full windows
/// at mimizuku's four warps, and a short window with a partial last key tile and query tile at
/// every warp count the launcher allows a power of two of.
///
/// # Errors
///
/// A device error, including an sm_75 device, where the area does not load.
pub fn rows(runtime: &WhisperRuntime, tolerances: &ToleranceFile) -> Result<Vec<LegRow>, LegError> {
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
