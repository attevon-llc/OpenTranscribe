//! Kernel-leg cases of the FP32 mode: the FP32 entries of `nembed`, `nattn` and
//! `nspan`, the unfused DeBERTa path with FP32 operands, and the `nf32` area, each against its
//! host reference with no rounding. FP32 values are judged in `rel_l2` and `max_abs` (an FP32
//! result has no FP16 ulp).

use cudakit::cudarc::driver::CudaSlice;
use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge, judge_f16};
use ot_whisper::parity::{Scale, ToleranceFile, compare_f32};
use ot_whisper::reference::ops::{add_inplace, gelu_erf, layer_norm_eps};

use super::relattn::{padded, unpadded};
use crate::kernels::NnRuntime;
use crate::kernels::deberta::{
    DebertaInputs, DebertaRel, DebertaScratch, DebertaUnfused, row_stride,
};
use crate::kernels::embed::{EmbedIds, EmbedNorm, EmbedTables};
use crate::kernels::fp32::{Fp32Glue, Norm32};
use crate::kernels::span::SpanKernels;
use crate::reference::deberta::{self, DebertaAttention, RelPositions, RelScores};
use crate::reference::embed::{EmbedInputs, EmbedShape, embed_ln_f32};
use crate::reference::span::first_subtoken;

/// Deterministic values that are not FP16 values: [`fp16_values`] plus a small FP32 part, so a
/// kernel that rounds anywhere shows it.
fn f32_values(len: usize, seed: u32, scale: f32, offset: f32) -> Vec<f32> {
    fp16_values(len, seed, scale, offset)
        .into_iter()
        .enumerate()
        .map(|(i, v)| v + scale * 1e-3 * ((i as f32) * 0.37 + seed as f32).sin())
        .collect()
}

fn judge32(
    kernel: &'static str,
    case: String,
    (got, want): (&[f32], &[f32]),
    tolerances: &ToleranceFile,
) -> Result<LegRow, LegError> {
    judge(kernel, case, compare_f32(got, want)?, tolerances)
}

/// Every FP32-mode case.
///
/// # Errors
///
/// A device error, including an sm_75 device (the `nattn` area does not load there).
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let mut rows = embed_rows(runtime, tolerances)?;
    rows.extend(attention_rows(runtime, tolerances)?);
    rows.extend(glue_rows(runtime, tolerances)?);
    rows.extend(gather_rows(runtime, tolerances)?);
    Ok(rows)
}

/// `nembed_ln_f32` at DeBERTa-v2's layout (GLiNER-PII: no positions or types, the mask, eps
/// 1e-7) over 4 items of 128 tokens, lengths 128, 77, 1, 0; one id outside the table.
fn embed_rows(runtime: &NnRuntime, tolerances: &ToleranceFile) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernel = EmbedNorm::load(runtime)?;
    let (batch, seq, d, vocab, bad_row) = (4, 128, 768, 1000, 200);
    let lens: Vec<u32> = vec![128, 77, 1, 0];
    let mut ids: Vec<i32> = (0..batch * seq)
        .map(|i| ((i * 37 + 11) % vocab) as i32)
        .collect();
    ids[bad_row] = vocab as i32;
    let word = f32_values(vocab * d, 50, 0.5, 0.0);
    let (w, b) = (f32_values(d, 51, 0.3, 1.0), f32_values(d, 52, 0.2, 0.0));
    let shape = EmbedShape {
        batch,
        seq,
        d,
        pos_offset: 0,
        pad_position: None,
        eps: 1e-7,
        mask_padded: true,
    };
    let (ids_dev, lens_dev) = (stream.clone_htod(&ids)?, stream.clone_htod(&lens)?);
    let (word_dev, w_dev, b_dev) = (
        stream.clone_htod(&word)?,
        stream.clone_htod(&w)?,
        stream.clone_htod(&b)?,
    );
    let (ids_view, lens_view) = (ids_dev.as_view(), lens_dev.as_view());
    let (word_view, w_view, b_view) = (word_dev.as_view(), w_dev.as_view(), b_dev.as_view());
    let mut out: CudaSlice<f32> = stream.alloc_zeros(batch * seq * d)?;
    kernel.launch(
        stream,
        (
            EmbedIds {
                ids: &ids_view,
                lens: &lens_view,
                type_ids: None,
            },
            EmbedTables {
                word: &word_view,
                pos: None,
                types: None,
                w: &w_view,
                b: &b_view,
            },
        ),
        &mut out.as_view_mut(),
        shape,
    )?;
    let inputs = EmbedInputs {
        ids: &ids,
        lens: &lens,
        type_ids: None,
        word: &word,
        pos: None,
        types: None,
        w: &w,
        b: &b,
    };
    let (mut got, mut want) = (stream.clone_dtoh(&out)?, embed_ln_f32(&inputs, shape));
    let bad = bad_row * d..(bad_row + 1) * d;
    let bad_got: Vec<f32> = got.drain(bad.clone()).collect();
    want.drain(bad);
    Ok(vec![
        judge32(
            "nembed_ln_f32",
            format!("deberta-v2: {batch} x {seq} tokens, d {d}, lengths {lens:?}"),
            (&got, &want),
            tolerances,
        )?,
        judge32(
            "nembed_ln_f32",
            "an id outside the table writes a NaN row".to_owned(),
            (
                &bad_got
                    .iter()
                    .map(|v| f32::from(v.is_nan()))
                    .collect::<Vec<_>>(),
                &vec![1.0; d],
            ),
            tolerances,
        )?,
    ])
}

/// `nattn_deberta_rel_f32` on FP32 terms (deberta-v3-small's 12 heads and 512 relative rows at
/// 512 positions, and 77 positions in rows of 80), and the unfused path with FP32 operands at
/// 2 items of 200 positions (one of 131), against the unrounded references.
fn attention_rows(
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
        let seed = 180 + 3 * index as u32;
        let scores = f32_values(n_rows * seq, seed, 40.0, 0.0);
        let c2p = f32_values(n_rows * shape.span2, seed + 1, 30.0, 0.0);
        let p2c = f32_values(n_rows * shape.span2, seed + 2, 30.0, 0.0);
        let table = positions.index_table(seq);
        let want = deberta::probabilities((&scores, &c2p, &p2c), &table, &lens, shape);
        let scores_dev = stream.clone_htod(&padded(&scores, seq, ld))?;
        let (c2p_dev, p2c_dev) = (stream.clone_htod(&c2p)?, stream.clone_htod(&p2c)?);
        let (table_dev, lens_dev) = (stream.clone_htod(&table)?, stream.clone_htod(&lens)?);
        let mut probs: CudaSlice<f32> = stream.alloc_zeros(n_rows * ld)?;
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
        rows.push(judge32(
            "nattn_deberta_rel_f32",
            format!(
                "{batch} x {heads} heads x [{seq}, {seq}] (rows of {ld}), {} relative rows, lengths {lens:?}",
                shape.span2
            ),
            (&unpadded(&stream.clone_dtoh(&probs)?, seq, ld), &want),
            tolerances,
        )?);
    }

    let path = DebertaUnfused::load(runtime)?;
    let shape = DebertaAttention {
        batch: 2,
        seq: 200,
        d: 768,
        head_dim: 64,
        positions,
    };
    let lens = vec![200u32, 131];
    let span2 = shape.scores().span2;
    let qkv = f32_values(shape.batch * shape.seq * 3 * shape.d, 190, 1.5, 0.0);
    let pos_q = f32_values(span2 * shape.d, 191, 1.5, 0.0);
    let pos_k = f32_values(span2 * shape.d, 192, 1.5, 0.0);
    let want = deberta::attention(&qkv, (&pos_q, &pos_k), &lens, shape);
    let (qkv_dev, pos_q_dev, pos_k_dev) = (
        stream.clone_htod(&qkv)?,
        stream.clone_htod(&pos_q)?,
        stream.clone_htod(&pos_k)?,
    );
    let index_dev = stream.clone_htod(&shape.positions.index_table(shape.seq))?;
    let lens_dev = stream.clone_htod(&lens)?;
    let mut scratch = DebertaScratch::<f32>::new(stream, shape)?;
    let mut out: CudaSlice<f32> = stream.alloc_zeros(shape.batch * shape.seq * shape.d)?;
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
    rows.push(judge32(
        "nattn_deberta_unfused_f32",
        format!(
            "{} x [{}, {}], heads of 64, 512 relative rows, lengths {lens:?}, FP32 strided-batched cuBLAS GEMMs",
            shape.batch, shape.seq, shape.d
        ),
        (&stream.clone_dtoh(&out)?, &want),
        tolerances,
    )?);
    Ok(rows)
}

/// `nf32_add_layernorm` at GLiNER-PII's width (512 rows of 768, eps 1e-7): the sum and the
/// norm; `nf32_gelu_erf` over a sweep of the MLP's range.
fn glue_rows(runtime: &NnRuntime, tolerances: &ToleranceFile) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let glue = Fp32Glue::load(runtime)?;
    let (n_rows, d, eps) = (512, 768, 1e-7f32);
    let x = f32_values(n_rows * d, 200, 3.0, 0.2);
    let dx = f32_values(n_rows * d, 201, 2.0, 0.0);
    let (w, b) = (f32_values(d, 202, 0.3, 1.0), f32_values(d, 203, 0.2, 0.0));
    let (mut x_dev, mut dx_dev) = (stream.clone_htod(&x)?, stream.clone_htod(&dx)?);
    let (w_dev, b_dev) = (stream.clone_htod(&w)?, stream.clone_htod(&b)?);
    glue.add_layernorm(
        stream,
        &mut x_dev.as_view_mut(),
        &mut dx_dev.as_view_mut(),
        Norm32 {
            w: &w_dev.as_view(),
            b: &b_dev.as_view(),
            eps,
        },
    )?;
    let mut sum = x.clone();
    add_inplace(&mut sum, &dx);
    let norm = layer_norm_eps(&sum, d, &w, &b, f64::from(eps));
    let case = format!("{n_rows} rows of {d}, eps {eps:e}");
    let mut rows = vec![
        judge32(
            "nf32_add_layernorm",
            format!("the residual sum: {case}"),
            (&stream.clone_dtoh(&x_dev)?, &sum),
            tolerances,
        )?,
        judge32(
            "nf32_add_layernorm",
            format!("the norm: {case}"),
            (&stream.clone_dtoh(&dx_dev)?, &norm),
            tolerances,
        )?,
    ];

    let n = 1 << 20;
    let inputs: Vec<f32> = (0..n)
        .map(|i| -12.0 + 24.0 * (i as f32) / n as f32)
        .collect();
    let mut v = stream.clone_htod(&inputs)?;
    glue.gelu(stream, &mut v.as_view_mut())?;
    let want: Vec<f32> = inputs.iter().map(|x| gelu_erf(*x)).collect();
    rows.push(judge32(
        "nf32_gelu_erf",
        format!("{n} values over [-12, 12)"),
        (&stream.clone_dtoh(&v)?, &want),
        tolerances,
    )?);
    Ok(rows)
}

/// `nspan_first_subtoken_f32`: 257 rows of 768 gathered from a 4 × 256-token FP32 pass (-1
/// slots and the last token included), rounded once to FP16.
fn gather_rows(runtime: &NnRuntime, tolerances: &ToleranceFile) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernels = SpanKernels::load(runtime)?;
    let (tokens, d) = (4 * 256, 768);
    let x = f32_values(tokens * d, 300, 4.0, 0.0);
    let index: Vec<i32> = (0..4 * 64)
        .map(|i| match i % 7 {
            0 => -1,
            _ => i32::try_from((i * 37) % tokens).unwrap_or(-1),
        })
        .chain([i32::try_from(tokens - 1).unwrap_or(-1)])
        .collect();
    let (x_dev, index_dev) = (stream.clone_htod(&x)?, stream.clone_htod(&index)?);
    let mut out: CudaSlice<u16> = stream.alloc_zeros(index.len() * d)?;
    kernels.first_subtoken_f32(
        stream,
        (&x_dev.as_view(), &index_dev.as_view()),
        &mut out.as_view_mut(),
        d,
    )?;
    Ok(vec![judge_f16(
        "nspan_first_subtoken_f32",
        format!("{} rows of {d} from FP32 [{tokens}, {d}]", index.len()),
        (&stream.clone_dtoh(&out)?, &first_subtoken(&x, &index, d)),
        Scale::Plain,
        tolerances,
    )?])
}
