//! Kernel-leg cases of the `nattn` area.

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::attn::LenFlashAttention;
use crate::reference::attn::{LenAttention, masked};

/// `(batch, seq, d, head_dim, lens)` of each case: BERT-base (12 heads of 64) and MiniLM (12
/// heads of 32) at 128 tokens, with full, partial, one-key and empty items; and a 512-token
/// batch whose lengths end inside, at and just past a 64-key tile.
fn cases() -> Vec<(usize, usize, usize, usize, Vec<u32>)> {
    vec![
        (4, 128, 768, 64, vec![128, 77, 1, 0]),
        (4, 128, 384, 32, vec![128, 77, 1, 0]),
        (3, 512, 768, 64, vec![511, 448, 449]),
        (3, 512, 384, 32, vec![512, 64, 65]),
    ]
}

/// Every case of `cases` at 4 warps, and the first two at every warp count.
///
/// # Errors
///
/// A device error, including an sm_75 device, where the area does not load.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let mut rows = Vec::new();
    for (index, (batch, seq, d, head_dim, lens)) in cases().into_iter().enumerate() {
        let warp_counts: &[usize] = if index < 2 { &[1, 2, 4, 8] } else { &[4] };
        let shape = LenAttention {
            batch,
            seq,
            d,
            head_dim,
            scale: LenAttention::default_scale(head_dim),
        };
        let qkv = fp16_values(batch * seq * 3 * d, 60 + index as u32, 3.0, 0.0);
        let qkv_dev = upload(stream, &qkv)?;
        let lens_dev = stream.clone_htod(&lens)?;
        let want = masked(&qkv, &lens, shape);
        for &warps in warp_counts {
            let attention = LenFlashAttention::load(runtime, warps)?;
            let mut out = stream.alloc_zeros::<u16>(batch * seq * d)?;
            attention.launch(
                stream,
                (&qkv_dev.as_view(), &lens_dev.as_view()),
                &mut out.as_view_mut(),
                shape,
            )?;
            let kernel = if head_dim == 64 {
                "nattn_flash_lens_h64"
            } else {
                "nattn_flash_lens_h32"
            };
            rows.push(judge_f16(
                kernel,
                format!(
                    "{batch} x [{seq}, {d}], heads of {head_dim}, lengths {lens:?}, {warps} warps"
                ),
                (&stream.clone_dtoh(&out)?, &want),
                Scale::Plain,
                tolerances,
            )?);
        }
    }
    Ok(rows)
}
