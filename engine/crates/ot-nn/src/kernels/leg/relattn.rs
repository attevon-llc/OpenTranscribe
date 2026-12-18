//! Kernel-leg cases of the `nattn` area's relative-position entries: MPNet's
//! `nattn_flash_relbias_h64`, DeBERTa-v2's `nattn_deberta_rel` alone, and the unfused DeBERTa
//! path around it (`nattn_deberta_unfused`: its GEMMs, the kernel and `P · V`).

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::attn::LenFlashAttention;
use crate::kernels::deberta::{
    DebertaInputs, DebertaRel, DebertaScratch, DebertaUnfused, row_stride,
};
use crate::reference::attn::LenAttention;
use crate::reference::deberta::{self, DebertaAttention, RelPositions, RelScores};
use crate::reference::relbias::{self, BUCKETS};

/// all-mpnet-base-v2 (12 heads of 64) at 128 tokens with full, partial, one-key and empty
/// items at every warp count, and 512 tokens with lengths at and around a 64-key tile edge
/// (distances past 128 share the last bucket).
///
/// # Errors
///
/// A device error, including an sm_75 device, where the area does not load.
pub(crate) fn relbias_rows(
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

/// `rows` rows of `width` values, each padded to `ld` with zeros.
pub(super) fn padded(values: &[f32], width: usize, ld: usize) -> Vec<f32> {
    values
        .chunks_exact(width)
        .flat_map(|row| {
            row.iter()
                .copied()
                .chain(std::iter::repeat_n(0.0, ld - width))
        })
        .collect()
}

/// The first `width` values of each `ld`-wide row.
pub(super) fn unpadded<T: Copy>(values: &[T], width: usize, ld: usize) -> Vec<T> {
    values
        .chunks_exact(ld)
        .flat_map(|row| row[..width].iter().copied())
        .collect()
}

/// `nattn_deberta_rel` on FP32 terms from the host: deberta-v3-small's 12 heads and 512
/// relative rows at 512 positions (full, mid-length and one-token items), and 77 positions
/// (rows padded to 80) with a padded item, against [`deberta::probabilities`].
///
/// # Errors
///
/// A device error.
pub(crate) fn deberta_rel_rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernel = DebertaRel::load(runtime)?;
    let positions = RelPositions::DEBERTA_V3;
    let mut rows = Vec::new();
    let cases: [(usize, usize, usize, Vec<u32>); 2] =
        [(3, 12, 512, vec![512, 257, 1]), (2, 4, 77, vec![77, 30])];
    for (index, (batch, heads, seq, lens)) in cases.into_iter().enumerate() {
        let shape = RelScores {
            batch,
            heads,
            seq,
            span2: 2 * positions.span(),
            scale: RelScores::default_scale(64),
        };
        let (ld, n_rows) = (row_stride(seq), batch * heads * seq);
        let seed = 80 + 3 * index as u32;
        let scores = fp16_values(n_rows * seq, seed, 40.0, 0.0);
        let c2p = fp16_values(n_rows * shape.span2, seed + 1, 30.0, 0.0);
        let p2c = fp16_values(n_rows * shape.span2, seed + 2, 30.0, 0.0);
        let table = positions.index_table(seq);
        let want = deberta::probabilities((&scores, &c2p, &p2c), &table, &lens, shape);
        let scores_dev = stream.clone_htod(&padded(&scores, seq, ld))?;
        let (c2p_dev, p2c_dev) = (stream.clone_htod(&c2p)?, stream.clone_htod(&p2c)?);
        let (table_dev, lens_dev) = (stream.clone_htod(&table)?, stream.clone_htod(&lens)?);
        let mut probs = stream.alloc_zeros::<u16>(n_rows * ld)?;
        kernel.launch(
            stream,
            (
                (
                    &scores_dev.as_view(),
                    &c2p_dev.as_view(),
                    &p2c_dev.as_view(),
                ),
                &table_dev.as_view(),
                &lens_dev.as_view(),
            ),
            &mut probs.as_view_mut(),
            shape,
        )?;
        rows.push(judge_f16(
            "nattn_deberta_rel",
            format!(
                "{batch} x {heads} heads x [{seq}, {seq}] (rows of {ld}), {} relative rows, lengths {lens:?}",
                shape.span2
            ),
            (&unpadded(&stream.clone_dtoh(&probs)?, seq, ld), &want),
            Scale::Plain,
            tolerances,
        )?);
    }
    Ok(rows)
}

/// The unfused path at deberta-v3-small's width (12 heads of 64, 256 buckets over 512
/// positions): 2 items of 200 positions (one padded to 131), against
/// [`deberta::attention`].
///
/// # Errors
///
/// A device error, including cudakit's matmul error.
pub(crate) fn deberta_unfused_rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let path = DebertaUnfused::load(runtime)?;
    let shape = DebertaAttention {
        batch: 2,
        seq: 200,
        d: 768,
        head_dim: 64,
        positions: RelPositions::DEBERTA_V3,
    };
    let lens = vec![200u32, 131];
    let span2 = shape.scores().span2;
    let qkv = fp16_values(shape.batch * shape.seq * 3 * shape.d, 90, 1.5, 0.0);
    let pos_q = fp16_values(span2 * shape.d, 91, 1.5, 0.0);
    let pos_k = fp16_values(span2 * shape.d, 92, 1.5, 0.0);
    let want = deberta::attention(&qkv, (&pos_q, &pos_k), &lens, shape);
    let (qkv_dev, pos_q_dev, pos_k_dev) = (
        upload(stream, &qkv)?,
        upload(stream, &pos_q)?,
        upload(stream, &pos_k)?,
    );
    let index_dev = stream.clone_htod(&shape.positions.index_table(shape.seq))?;
    let lens_dev = stream.clone_htod(&lens)?;
    let mut scratch = DebertaScratch::new(stream, shape)?;
    let mut out = stream.alloc_zeros::<u16>(shape.batch * shape.seq * shape.d)?;
    path.launch(
        runtime,
        DebertaInputs {
            qkv: &qkv_dev.as_view(),
            pos_q: &pos_q_dev.as_view(),
            pos_k: &pos_k_dev.as_view(),
            index: &index_dev.as_view(),
            lens: &lens_dev.as_view(),
        },
        &mut scratch,
        &mut out.as_view_mut(),
    )?;
    Ok(vec![judge_f16(
        "nattn_deberta_unfused",
        format!(
            "{} x [{}, {}], heads of 64, 512 relative rows, lengths {lens:?}, strided-batched cuBLAS GEMMs",
            shape.batch, shape.seq, shape.d
        ),
        (&stream.clone_dtoh(&out)?, &want),
        Scale::Plain,
        tolerances,
    )?])
}
