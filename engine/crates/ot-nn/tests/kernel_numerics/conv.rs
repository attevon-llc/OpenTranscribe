//! `nconv`: the im2col and the channel group norm in the kernels' arithmetic. Planted: the
//! im2col's stride off by one, the group norm's statistics taken over channels (a layer norm)
//! instead of over time.

use ot_nn::reference::conv::{ChannelNorm, Conv1d, groupnorm_time, im2col1d};
use ot_nn::reference::scale;
use ot_whisper::parity::Scale;
use ot_whisper::reference::enc::round_f16;

use crate::{compare_halves, fails_by_margin, passes, values};

/// The kernel's im2col: one output element per thread, the source index from the stride.
fn emulate_im2col(x: &[f32], shape: Conv1d, stride: usize) -> Vec<f32> {
    let frames_out = shape.frames_out();
    let width = shape.k * shape.c_in;
    (0..shape.batch * frames_out * width)
        .map(|i| {
            let (row, col) = (i / width, i % width);
            let (g, t) = (row / frames_out, row % frames_out);
            let (j, c) = (col / shape.c_in, col % shape.c_in);
            let at = t * stride + j;
            if at >= shape.pad && at - shape.pad < shape.frames_in {
                x[(g * shape.frames_in + at - shape.pad) * shape.c_in + c]
            } else {
                0.0
            }
        })
        .collect()
}

#[test]
fn im2col_copies_exactly_and_a_stride_off_by_one_fails() {
    let shape = Conv1d {
        batch: 2,
        c_in: 3,
        frames_in: 103,
        k: 10,
        stride: 5,
        pad: 2,
    };
    let x = values(shape.batch * shape.frames_in * shape.c_in, 11, 1.0, 0.0);
    let want = im2col1d(&x, shape);
    passes(
        "nconv_im2col1d",
        &compare_halves(
            &emulate_im2col(&x, shape, shape.stride),
            &want,
            Scale::Plain,
        ),
    );
    fails_by_margin(
        "nconv_im2col1d",
        &compare_halves(
            &emulate_im2col(&x, shape, shape.stride + 1),
            &want,
            Scale::Plain,
        ),
        "stride off by one",
    );
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Axis {
    Time,
    Channels,
}

/// The kernel's group norm: FP32 sums (lane partials over a warp's stride of frames, added in
/// warp order), mean then biased variance, `1 / sqrt` (the device's `rsqrtf` is within 2 ulp),
/// output rounded once. With [`Axis::Channels`] the statistics run over each frame's channels.
fn emulate_groupnorm(x: &[f32], w: &[f32], b: &[f32], shape: ChannelNorm, axis: Axis) -> Vec<f32> {
    let ChannelNorm {
        batch,
        channels,
        frames,
        eps,
    } = shape;
    const WARPS: usize = 8;
    let at = |g: usize, t: usize, c: usize| (g * frames + t) * channels + c;
    let stats = |values: &[f32]| {
        let mut partial = [0.0f32; WARPS];
        for (i, v) in values.iter().enumerate() {
            partial[i % WARPS] += v;
        }
        let mean = partial.iter().sum::<f32>() / values.len() as f32;
        let mut partial = [0.0f32; WARPS];
        for (i, v) in values.iter().enumerate() {
            partial[i % WARPS] += (v - mean) * (v - mean);
        }
        let var = partial.iter().sum::<f32>() / values.len() as f32;
        (mean, 1.0 / (var + eps).sqrt())
    };
    let mut out = vec![0.0f32; x.len()];
    for g in 0..batch {
        match axis {
            Axis::Time => {
                for c in 0..channels {
                    let column: Vec<f32> = (0..frames).map(|t| x[at(g, t, c)]).collect();
                    let (mean, rstd) = stats(&column);
                    for t in 0..frames {
                        out[at(g, t, c)] = round_f16((x[at(g, t, c)] - mean) * rstd * w[c] + b[c]);
                    }
                }
            }
            Axis::Channels => {
                for t in 0..frames {
                    let (mean, rstd) = stats(&x[at(g, t, 0)..at(g, t, 0) + channels]);
                    for c in 0..channels {
                        out[at(g, t, c)] = round_f16((x[at(g, t, c)] - mean) * rstd * w[c] + b[c]);
                    }
                }
            }
        }
    }
    out
}

#[test]
fn group_norm_over_time_passes_and_over_channels_fails() {
    let shape = ChannelNorm {
        batch: 2,
        channels: 40,
        frames: 600,
        eps: 1e-5,
    };
    // Each channel its own offset and spread, so statistics over channels differ from those
    // over time.
    let x: Vec<f32> = values(shape.batch * shape.frames * shape.channels, 12, 1.0, 0.0)
        .iter()
        .enumerate()
        .map(|(i, v)| {
            let c = (i % shape.channels) as f32;
            round_f16(v * (0.5 + c / 20.0) + c / 8.0)
        })
        .collect();
    let (w, b) = (values(40, 13, 0.3, 1.0), values(40, 14, 0.2, 0.0));
    let want = groupnorm_time(&x, &w, &b, shape);
    let element_scale = scale::groupnorm_time(&x, &w, &b, shape);
    let judged = |got: &[f32]| compare_halves(got, &want, Scale::PerElement(&element_scale));
    passes(
        "nconv_groupnorm_time",
        &judged(&emulate_groupnorm(&x, &w, &b, shape, Axis::Time)),
    );
    fails_by_margin(
        "nconv_groupnorm_time",
        &judged(&emulate_groupnorm(&x, &w, &b, shape, Axis::Channels)),
        "statistics over channels instead of time",
    );
}
