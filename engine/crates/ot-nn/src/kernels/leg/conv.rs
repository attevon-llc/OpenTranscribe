//! Kernel-leg cases of the `nconv` area, at wav2vec2-base's sizes (feature encoder conv
//! kernels `[10, 3, 3, 3, 3, 2, 2]`, strides `[5, 2, 2, 2, 2, 2, 2]`, 512 channels; positional
//! convolution 768 channels, k 128, pad 64, 16 groups).

use ot_whisper::kernels::leg::{LegError, LegRow, fp16_values, judge_f16, upload};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::conv::{ChannelAffine, ConvKernels};
use crate::reference::conv::{
    ChannelNorm, Conv1d, GroupedConv, grouped_masked, grouped_scale_masked, groupnorm_time_masked,
    im2col1d,
};
use crate::reference::scale;

/// conv0 over two 4 s clips, conv1 (k 3, s 2) and conv5 (k 2, s 2) over 512 channels; the
/// group norm after conv0 over the same clips' 12,799 frames, whole and with the second clip
/// shorter (the padding of a batch); the positional convolution over 100 frames (wider than the
/// kernel), whole and with the second item shorter.
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let kernels = ConvKernels::load(runtime)?;
    let mut rows = im2col_rows(runtime, &kernels, tolerances)?;
    for lens in [[12_799, 12_799], [12_799, 7_001]] {
        rows.push(groupnorm_row(runtime, &kernels, tolerances, lens)?);
    }
    for lens in [[100, 100], [100, 61]] {
        rows.push(grouped_row(runtime, &kernels, tolerances, lens)?);
    }
    Ok(rows)
}

/// The im2col of wav2vec2's conv0, conv1 and conv5, and a padded one.
fn im2col_rows(
    runtime: &NnRuntime,
    kernels: &ConvKernels,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let mut rows = Vec::new();
    let convs = [
        (
            "conv0",
            Conv1d {
                batch: 2,
                c_in: 1,
                frames_in: 64_000,
                k: 10,
                stride: 5,
                pad: 0,
            },
        ),
        (
            "conv1",
            Conv1d {
                batch: 2,
                c_in: 512,
                frames_in: 1_999,
                k: 3,
                stride: 2,
                pad: 0,
            },
        ),
        (
            "conv5",
            Conv1d {
                batch: 2,
                c_in: 512,
                frames_in: 199,
                k: 2,
                stride: 2,
                pad: 0,
            },
        ),
        (
            "padded",
            Conv1d {
                batch: 3,
                c_in: 6,
                frames_in: 31,
                k: 3,
                stride: 2,
                pad: 1,
            },
        ),
    ];
    for (seed, (name, shape)) in (70..).zip(convs) {
        let x = fp16_values(shape.batch * shape.frames_in * shape.c_in, seed, 1.0, 0.0);
        let x_dev = upload(stream, &x)?;
        let mut cols =
            stream.alloc_zeros::<u16>(shape.batch * shape.frames_out() * shape.k * shape.c_in)?;
        kernels.im2col1d(stream, &x_dev.as_view(), &mut cols.as_view_mut(), shape)?;
        rows.push(judge_f16(
            "nconv_im2col1d",
            format!("{name}: {shape:?}"),
            (&stream.clone_dtoh(&cols)?, &im2col1d(&x, shape)),
            Scale::Plain,
            tolerances,
        )?);
    }
    Ok(rows)
}

/// The group norm after conv0 over items of `lens` valid frames each.
fn groupnorm_row(
    runtime: &NnRuntime,
    kernels: &ConvKernels,
    tolerances: &ToleranceFile,
    lens: [usize; 2],
) -> Result<LegRow, LegError> {
    let stream = runtime.stream();
    let norm = ChannelNorm {
        batch: 2,
        channels: 512,
        frames: 12_799,
        eps: 1e-5,
    };
    let x = fp16_values(norm.batch * norm.frames * norm.channels, 80, 3.0, 0.5);
    let (w, b) = (
        fp16_values(512, 81, 0.3, 1.0),
        fp16_values(512, 82, 0.2, 0.0),
    );
    let (x_dev, w_dev, b_dev) = (
        upload(stream, &x)?,
        upload(stream, &w)?,
        upload(stream, &b)?,
    );
    let mut out = stream.alloc_zeros::<u16>(x.len())?;
    let (w_view, b_view) = (w_dev.as_view(), b_dev.as_view());
    let lens_dev = stream.clone_htod(&lens.map(|l| l as u32))?;
    kernels.groupnorm_time(
        stream,
        (
            &x_dev.as_view(),
            ChannelAffine {
                w: &w_view,
                b: &b_view,
            },
            &lens_dev.as_view(),
        ),
        &mut out.as_view_mut(),
        norm,
    )?;
    let element_scale = scale::groupnorm_time_masked(&x, &w, &b, norm, &lens);
    judge_f16(
        "nconv_groupnorm_time",
        format!("{norm:?} lens {lens:?}"),
        (
            &stream.clone_dtoh(&out)?,
            &groupnorm_time_masked(&x, &w, &b, norm, &lens),
        ),
        Scale::PerElement(&element_scale),
        tolerances,
    )
}

/// The positional convolution over items of `lens` valid frames each.
fn grouped_row(
    runtime: &NnRuntime,
    kernels: &ConvKernels,
    tolerances: &ToleranceFile,
    lens: [usize; 2],
) -> Result<LegRow, LegError> {
    let stream = runtime.stream();
    let conv = GroupedConv {
        batch: 2,
        channels: 768,
        groups: 16,
        frames_in: 100,
        k: 128,
        pad: 64,
    };
    let x = fp16_values(conv.batch * conv.frames_in * conv.channels, 83, 1.0, 0.0);
    let w = fp16_values(
        conv.channels * conv.k * conv.group_channels(),
        84,
        0.02,
        0.0,
    );
    let b = fp16_values(conv.channels, 85, 0.2, 0.0);
    let (x_dev, w_dev, b_dev) = (
        upload(stream, &x)?,
        upload(stream, &w)?,
        upload(stream, &b)?,
    );
    let mut out = stream.alloc_zeros::<u16>(conv.batch * conv.frames_out() * conv.channels)?;
    let lens_dev = stream.clone_htod(&lens.map(|l| l as u32))?;
    kernels.grouped(
        stream,
        (
            &x_dev.as_view(),
            &w_dev.as_view(),
            &b_dev.as_view(),
            &lens_dev.as_view(),
        ),
        &mut out.as_view_mut(),
        conv,
    )?;
    let element_scale = grouped_scale_masked(&x, &w, &b, conv, &lens);
    judge_f16(
        "nconv_grouped",
        format!("{conv:?} lens {lens:?}"),
        (
            &stream.clone_dtoh(&out)?,
            &grouped_masked(&x, &w, &b, conv, &lens),
        ),
        Scale::PerElement(&element_scale),
        tolerances,
    )
}
