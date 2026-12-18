//! Kernel-leg cases of the `nembed` area.

use cudakit::cudarc::driver::CudaSlice;
use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::embed::{EmbedIds, EmbedNorm, EmbedTables};
use crate::reference::embed::{EmbedInputs, EmbedShape, embed_ln};
use crate::reference::scale;

/// One embedding layout: name, positions, token types, offset, pad position, epsilon, mask.
type Layout = (&'static str, usize, usize, i32, Option<i32>, f32, bool);

/// The three layouts at model width: BERT (toxic-bert, 512 positions, 2 types, eps 1e-12),
/// XLM-R (positions after `padding_idx` 1, eps 1e-5) and DeBERTa-v2 (no positions or types, the
/// mask applied, eps 1e-7); a batch of 4 items of 128 tokens with lengths 128, 77, 1 and 0. One
/// id is outside the table: its row must be NaN, judged on its own (a NaN in the oracle makes
/// the relative L2 of a whole case undefined), the rest judged against the reference.
const LAYOUTS: [Layout; 3] = [
    ("bert", 512, 2, 0, None, 1e-12, false),
    ("xlm-r", 514, 1, 2, Some(1), 1e-5, false),
    ("deberta-v2", 0, 0, 0, None, 1e-7, true),
];

/// The token row whose id is outside the table (item 1, a valid token).
const BAD_ROW: usize = 200;

/// Every layout of `LAYOUTS`.
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernel = EmbedNorm::load(runtime)?;
    let (batch, seq, d, vocab) = (4, 128, 768, 1000);
    let lens: Vec<u32> = vec![128, 77, 1, 0];
    let mut ids: Vec<i32> = (0..batch * seq)
        .map(|i| ((i * 37 + 11) % vocab) as i32)
        .collect();
    ids[BAD_ROW] = vocab as i32;
    let type_ids: Vec<i32> = (0..batch * seq).map(|i| (i % 3 == 0) as i32).collect();
    let word = fp16_values(vocab * d, 50, 0.5, 0.0);
    let (w, b) = (fp16_values(d, 51, 0.3, 1.0), fp16_values(d, 52, 0.2, 0.0));
    let ids_dev = stream.clone_htod(&ids)?;
    let type_dev = stream.clone_htod(&type_ids)?;
    let lens_dev = stream.clone_htod(&lens)?;
    let (word_dev, w_dev, b_dev) = (
        upload(stream, &word)?,
        upload(stream, &w)?,
        upload(stream, &b)?,
    );
    let mut rows = Vec::new();
    for (name, positions, types, pos_offset, pad_position, eps, mask_padded) in LAYOUTS {
        let pos = fp16_values(positions * d, 53, 0.5, 0.0);
        let table = fp16_values(types * d, 54, 0.5, 0.0);
        let pos_dev: Option<CudaSlice<u16>> =
            (positions > 0).then(|| upload(stream, &pos)).transpose()?;
        let types_dev: Option<CudaSlice<u16>> =
            (types > 0).then(|| upload(stream, &table)).transpose()?;
        let shape = EmbedShape {
            batch,
            seq,
            d,
            pos_offset,
            pad_position,
            eps,
            mask_padded,
        };
        let (word_view, w_view, b_view) = (word_dev.as_view(), w_dev.as_view(), b_dev.as_view());
        let pos_view = pos_dev.as_ref().map(CudaSlice::as_view);
        let types_view = types_dev.as_ref().map(CudaSlice::as_view);
        let (ids_view, lens_view, type_view) =
            (ids_dev.as_view(), lens_dev.as_view(), type_dev.as_view());
        let mut out = stream.alloc_zeros::<u16>(batch * seq * d)?;
        kernel.launch(
            stream,
            (
                EmbedIds {
                    ids: &ids_view,
                    lens: &lens_view,
                    type_ids: (types > 1).then_some(&type_view),
                },
                EmbedTables {
                    word: &word_view,
                    pos: pos_view.as_ref(),
                    types: types_view.as_ref(),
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
            type_ids: (types > 1).then_some(type_ids.as_slice()),
            word: &word,
            pos: (positions > 0).then_some(pos.as_slice()),
            types: (types > 0).then_some(table.as_slice()),
            w: &w,
            b: &b,
        };
        let mut element_scale = scale::embed_ln(&inputs, shape);
        let (mut got, mut want) = (stream.clone_dtoh(&out)?, embed_ln(&inputs, shape));
        let bad = BAD_ROW * d..(BAD_ROW + 1) * d;
        let (bad_got, bad_want): (Vec<u16>, Vec<f32>) = (
            got.drain(bad.clone()).collect(),
            want.drain(bad.clone()).collect(),
        );
        element_scale.drain(bad);
        rows.push(judge_f16(
            "nembed_ln",
            format!("{name}: {batch} x {seq} tokens, d {d}, lengths {lens:?}"),
            (&got, &want),
            Scale::PerElement(&element_scale),
            tolerances,
        )?);
        rows.push(judge_f16(
            "nembed_ln",
            format!("{name}: an id outside the table writes a NaN row"),
            (&bad_got, &bad_want),
            Scale::PerElement(&vec![1.0; d]),
            tolerances,
        )?);
    }
    Ok(rows)
}
