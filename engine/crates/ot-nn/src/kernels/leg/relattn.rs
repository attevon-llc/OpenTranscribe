//! Kernel-leg cases of the `nattn` area's relative-position entries: MPNet's
//! `nattn_flash_relbias_h64`.

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::attn::LenFlashAttention;
use crate::reference::attn::LenAttention;
use crate::reference::relbias::{self, BUCKETS};

/// all-mpnet-base-v2 (12 heads of 64) at 128 tokens with full, partial, one-key and empty
/// items at every warp count, and 512 tokens with lengths at and around a 64-key tile edge
/// (distances past 128 share the last bucket).
///
/// # Errors
///
/// A device error, including an sm_75 device, where the area does not load.
pub fn relbias_rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let mut rows = Vec::new();
    let d = 768;
    let table = fp16_values(d / 64 * BUCKETS, 70, 2.0, 0.0);
    let table_dev = stream.clone_htod(&table)?;
    let cases: [(usize, usize, Vec<u32>, &[usize]); 2] = [
        (4, 128, vec![128, 77, 1, 0], &[1, 2, 4, 8]),
        (3, 512, vec![511, 448, 449], &[4]),
    ];
    for (index, (batch, seq, lens, warp_counts)) in cases.into_iter().enumerate() {
        let shape = LenAttention {
            batch,
            seq,
            d,
            head_dim: 64,
            scale: LenAttention::default_scale(64),
        };
        let qkv = fp16_values(batch * seq * 3 * d, 71 + index as u32, 3.0, 0.0);
        let qkv_dev = upload(stream, &qkv)?;
        let lens_dev = stream.clone_htod(&lens)?;
        let want = relbias::attention(&qkv, &lens, &table, shape);
        for &warps in warp_counts {
            let attention = LenFlashAttention::load(runtime, warps)?;
            let mut out = stream.alloc_zeros::<u16>(batch * seq * d)?;
            attention.launch_relbias(
                stream,
                (
                    &qkv_dev.as_view(),
                    &lens_dev.as_view(),
                    &table_dev.as_view(),
                ),
                &mut out.as_view_mut(),
                shape,
            )?;
            rows.push(judge_f16(
                "nattn_flash_relbias_h64",
                format!("{batch} x [{seq}, {d}], MPNet bias, lengths {lens:?}, {warps} warps"),
                (&stream.clone_dtoh(&out)?, &want),
                Scale::Plain,
                tolerances,
            )?);
        }
    }
    Ok(rows)
}
