//! Kernel-leg cases of the `nspan` area.

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::span::SpanKernels;
use crate::reference::span::{MarkerShape, first_subtoken, markerv0};

/// The gathers at GLiNER-PII's width (768) over a 4 × 256-token pass: 64 word slots of four
/// rows with indices in every row, -1 slots and the last token; the span sum at 4 rows of 40
/// word slots (lengths 40, 17, 1, 0), 12 widths and 3,072 columns, the real model's shapes.
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let kernels = SpanKernels::load(runtime)?;
    let mut rows = Vec::new();
    let (tokens, d) = (4 * 256, 768);
    let x = fp16_values(tokens * d, 300, 4.0, 0.0);
    let index: Vec<i32> = (0..4 * 64)
        .map(|i| match i % 7 {
            0 => -1,
            _ => i32::try_from((i * 37) % tokens).unwrap_or(-1),
        })
        .chain([i32::try_from(tokens - 1).unwrap_or(-1)])
        .collect();
    let (x_dev, index_dev) = (upload(stream, &x)?, stream.clone_htod(&index)?);
    let mut out = stream.alloc_zeros::<u16>(index.len() * d)?;
    kernels.first_subtoken(
        stream,
        (&x_dev.as_view(), &index_dev.as_view()),
        &mut out.as_view_mut(),
        d,
    )?;
    rows.push(judge_f16(
        "nspan_first_subtoken",
        format!("{} rows of {d} from [{tokens}, {d}]", index.len()),
        (&stream.clone_dtoh(&out)?, &first_subtoken(&x, &index, d)),
        Scale::Plain,
        tolerances,
    )?);

    let shape = MarkerShape {
        rows: 4,
        words: 40,
        max_width: 12,
        wide: 3072,
    };
    let per_word = shape.rows * shape.words * shape.wide;
    let (a, b) = (
        fp16_values(per_word, 301, 2.0, 0.0),
        fp16_values(per_word, 302, 2.0, 0.0),
    );
    let bias = fp16_values(shape.wide, 303, 1.0, 0.0);
    let lens = [40u32, 17, 1, 0];
    let mut out = stream.alloc_zeros::<u16>(per_word * shape.max_width)?;
    let (a_dev, b_dev, bias_dev, lens_dev) = (
        stream.clone_htod(&a)?,
        stream.clone_htod(&b)?,
        stream.clone_htod(&bias)?,
        stream.clone_htod(&lens)?,
    );
    kernels.markerv0(
        stream,
        (
            &a_dev.as_view(),
            &b_dev.as_view(),
            &bias_dev.as_view(),
            &lens_dev.as_view(),
        ),
        &mut out.as_view_mut(),
        shape,
    )?;
    rows.push(judge_f16(
        "nspan_markerv0",
        "4 x 40 words x 12 widths x 3072, lengths 40/17/1/0".to_owned(),
        (
            &stream.clone_dtoh(&out)?,
            &markerv0(&a, &b, &bias, &lens, shape),
        ),
        Scale::Plain,
        tolerances,
    )?);
    Ok(rows)
}
