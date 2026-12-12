//! `nconv`: the im2col and the channel group norm in the kernels' arithmetic. Planted: the
//! im2col's stride off by one, the group norm's statistics taken over channels (a layer norm)
//! instead of over time.

use ot_nn::reference::conv::{
    ChannelNorm, Conv1d, GroupedConv, channel_stats, grouped_masked, grouped_scale_masked,
    groupnorm_time, groupnorm_time_masked, im2col1d,
};
use ot_nn::reference::scale;
use ot_whisper::parity::Scale;
use ot_whisper::reference::enc::round_f16;

use crate::blocked::BlockedSum;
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

/// Warps a `nconv_groupnorm_time` block strides over time with (`NORM_THREADS / 32`).
const WARPS: usize = 8;

/// One pass of the kernel's sum: warp `w`'s thread adds terms `w, w + 8, ...` in the device's
/// order ([`BlockedSum`]), and the eight partials meet in warp order.
fn warp_sums(terms: impl Iterator<Item = f32> + Clone) -> f32 {
    (0..WARPS)
        .map(|w| {
            let mut sum = BlockedSum::new();
            terms
                .clone()
                .skip(w)
                .step_by(WARPS)
                .for_each(|v| sum.add(v));
            sum.finish()
        })
        .fold(0.0f32, |total, partial| total + partial)
}

/// The kernel's statistics of one channel: the mean, then the biased variance about it (the
/// device's `rsqrtf` is within 2 ulp of `1 / sqrt`). The host rounds each square before adding it
/// where the device contracts `v * v + sum` to an FMA; that is below the reference's own gap.
fn emulate_stats(values: &[f32], eps: f32) -> (f32, f32) {
    let mean = warp_sums(values.iter().copied()) / values.len() as f32;
    let var = warp_sums(values.iter().map(|v| (v - mean) * (v - mean))) / values.len() as f32;
    (mean, 1.0 / (var + eps).sqrt())
}

/// The kernel's group norm over the first `lens[g]` frames of item `g`: FP32 sums
/// ([`emulate_stats`]), output rounded once, zeros past `lens[g]`. With [`Axis::Channels`] the
/// statistics run over each frame's channels instead (every frame valid).
fn emulate_groupnorm(
    (x, w, b): (&[f32], &[f32], &[f32]),
    shape: ChannelNorm,
    axis: Axis,
    lens: &[usize],
) -> Vec<f32> {
    let ChannelNorm {
        batch,
        channels,
        frames,
        eps,
    } = shape;
    let at = |g: usize, t: usize, c: usize| (g * frames + t) * channels + c;
    let stats = |values: &[f32]| emulate_stats(values, eps);
    let mut out = vec![0.0f32; x.len()];
    for g in 0..batch {
        match axis {
            Axis::Time => {
                let valid = lens[g].min(frames);
                for c in 0..channels {
                    let column: Vec<f32> = (0..valid).map(|t| x[at(g, t, c)]).collect();
                    let (mean, rstd) = stats(&column);
                    for t in 0..valid {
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
        &judged(&emulate_groupnorm(
            (&x, &w, &b),
            shape,
            Axis::Time,
            &[shape.frames; 2],
        )),
    );
    fails_by_margin(
        "nconv_groupnorm_time",
        &judged(&emulate_groupnorm(
            (&x, &w, &b),
            shape,
            Axis::Channels,
            &[shape.frames; 2],
        )),
        "statistics over channels instead of time",
    );
}

/// Frames of the first feature layer's output for a 20 s clip: `(320,000 - 10) / 5 + 1`.
const FRAMES_20S: usize = 63_999;

/// FP16 frames holding `32768` (2^15) `big` times, then ones: 2^24 once `big` is 512, past which
/// an FP32 sum started at 2^24 rounds every `+ 1` back.
fn big_then_ones(big: usize, ones: usize) -> Vec<f32> {
    std::iter::repeat_n(32768.0, big)
        .chain(std::iter::repeat_n(1.0, ones))
        .collect()
}

#[test]
fn a_channel_of_two_to_the_24_then_ones_keeps_its_ones() {
    // Each warp's thread sees 512 values of 2^15 then 1,000 ones: its partial is 2^24 + 1,000.
    // An FP32 sum in frame order stops at 2^24 (every `+ 1` rounds back, 8,000 ones lost over
    // the eight warps); in blocks the ones of later blocks add up and the sum is exact.
    let column = big_then_ones(512 * WARPS, 1_000 * WARPS);
    let exact = column.iter().map(|v| f64::from(*v)).sum::<f64>() / column.len() as f64;
    assert_eq!(exact, (f64::from(1u32 << 27) + 8_000.0) / 12_096.0);
    let (mean, _) = emulate_stats(&column, 1e-5);
    let ulps = (f64::from(mean) - exact).abs() / f64::from(f32::EPSILON) / exact;
    assert!(
        ulps <= 1.0,
        "mean {mean} is {ulps:.0} ulp from the exact {exact}: the ones after 2^24 were lost"
    );
}

/// Worst relative error over `channels` channels of the kernel's mean and of its standard
/// deviation (the variance's square root), against [`channel_stats`] in `f64`.
fn stats_error(x: &[f32], shape: ChannelNorm, emulate: impl Fn(&[f32]) -> (f32, f32)) -> f64 {
    let ChannelNorm {
        channels, frames, ..
    } = shape;
    (0..channels)
        .map(|c| {
            let column: Vec<f32> = (0..frames).map(|t| x[t * channels + c]).collect();
            let (mean, rstd) = channel_stats(x, shape, 0, c);
            let (got_mean, got_rstd) = emulate(&column);
            let mean_error = (f64::from(got_mean) - mean).abs() / mean.abs();
            let sd_error = (1.0 / f64::from(got_rstd) / (1.0 / rstd) - 1.0).abs();
            mean_error.max(sd_error)
        })
        .fold(0.0, f64::max)
}

#[test]
fn the_first_conv_group_norm_at_20_seconds_is_closer_to_float64_than_a_sequential_sum() {
    let shape = ChannelNorm {
        batch: 1,
        channels: 8,
        frames: FRAMES_20S,
        eps: 1e-5,
    };
    // Values of one sign about 1: the same-sign sums are the ones whose error grows with the
    // number of terms.
    let x = values(shape.frames * shape.channels, 21, 0.5, 1.0);
    let blocked = stats_error(&x, shape, |column| emulate_stats(column, shape.eps));
    let sequential = stats_error(&x, shape, |column| {
        let eps = shape.eps;
        let sum = |terms: &mut dyn Iterator<Item = f32>| {
            let mut partial = [0.0f32; WARPS];
            terms.enumerate().for_each(|(i, v)| partial[i % WARPS] += v);
            partial.iter().fold(0.0f32, |total, p| total + p)
        };
        let mean = sum(&mut column.iter().copied()) / column.len() as f32;
        let var = sum(&mut column.iter().map(|v| (v - mean) * (v - mean))) / column.len() as f32;
        (mean, 1.0 / (var + eps).sqrt())
    });
    eprintln!(
        "first-conv group norm, 63,999 frames: blocked {blocked:.2e}, sequential {sequential:.2e} (worst relative error of mean and standard deviation against f64)"
    );
    assert!(
        blocked * 2.0 <= sequential,
        "blocked {blocked:.2e} is not under half of the sequential sum's {sequential:.2e}"
    );
}

#[test]
fn group_norm_of_a_padded_clip_is_the_clip_alone_and_counting_the_padding_fails() {
    // Item 1 is a 380-frame clip padded to 600 with a loud tail: the statistics must stop at 380
    // and the tail must come out as zeros.
    let shape = ChannelNorm {
        batch: 2,
        channels: 40,
        frames: 600,
        eps: 1e-5,
    };
    let lens = [600, 380];
    let mut x = values(shape.batch * shape.frames * shape.channels, 16, 1.0, 0.3);
    for t in lens[1]..shape.frames {
        for c in 0..shape.channels {
            x[(shape.frames + t) * shape.channels + c] = round_f16(25.0 - c as f32 / 4.0);
        }
    }
    let (w, b) = (values(40, 17, 0.3, 1.0), values(40, 18, 0.2, 0.0));
    let want = groupnorm_time_masked(&x, &w, &b, shape, &lens);
    let element_scale = scale::groupnorm_time_masked(&x, &w, &b, shape, &lens);
    let judged = |got: &[f32]| compare_halves(got, &want, Scale::PerElement(&element_scale));
    passes(
        "nconv_groupnorm_time",
        &judged(&emulate_groupnorm((&x, &w, &b), shape, Axis::Time, &lens)),
    );
    fails_by_margin(
        "nconv_groupnorm_time",
        &judged(&emulate_groupnorm(
            (&x, &w, &b),
            shape,
            Axis::Time,
            &[shape.frames; 2],
        )),
        "the padded frames counted in the statistics",
    );
    // The clip's own bytes do not depend on the padding behind it.
    let alone = ChannelNorm {
        frames: lens[1],
        batch: 1,
        ..shape
    };
    let clip: Vec<f32> = x[shape.frames * shape.channels..][..lens[1] * shape.channels].to_vec();
    let solo = emulate_groupnorm((&clip, &w, &b), alone, Axis::Time, &[lens[1]]);
    let padded = emulate_groupnorm((&x, &w, &b), shape, Axis::Time, &lens);
    assert_eq!(
        solo[..],
        padded[shape.frames * shape.channels..][..lens[1] * shape.channels]
    );
}

/// The kernel's grouped convolution: taps in order, each over the group's channels, FP32, the
/// bias added last, rounded once; input frames at or past `lens[g]` read as zero.
fn emulate_grouped(
    x: &[f32],
    w: &[f32],
    b: &[f32],
    shape: GroupedConv,
    lens: &[usize],
) -> Vec<f32> {
    let cg = shape.group_channels();
    let mut out = Vec::new();
    for g in 0..shape.batch {
        let valid = lens[g].min(shape.frames_in);
        for t in 0..shape.frames_out() {
            for o in 0..shape.channels {
                let grp = o / cg;
                let mut sum = 0.0f32;
                for j in 0..shape.k {
                    let Some(src) = (t + j).checked_sub(shape.pad).filter(|s| *s < valid) else {
                        continue;
                    };
                    for c in 0..cg {
                        sum += x[(g * shape.frames_in + src) * shape.channels + grp * cg + c]
                            * w[(o * shape.k + j) * cg + c];
                    }
                }
                out.push(round_f16(sum + b[o]));
            }
        }
    }
    out
}

#[test]
fn positional_conv_of_a_padded_clip_reads_zeros_and_reading_the_padding_fails() {
    let shape = GroupedConv {
        batch: 2,
        channels: 128,
        groups: 4,
        frames_in: 60,
        k: 16,
        pad: 8,
    };
    let lens = [60, 33];
    let x = values(shape.batch * shape.frames_in * shape.channels, 19, 1.0, 0.0);
    let w = values(
        shape.channels * shape.k * shape.group_channels(),
        20,
        0.1,
        0.0,
    );
    let b = values(shape.channels, 22, 0.2, 0.0);
    let want = grouped_masked(&x, &w, &b, shape, &lens);
    let element_scale = grouped_scale_masked(&x, &w, &b, shape, &lens);
    let judged = |got: &[f32]| compare_halves(got, &want, Scale::PerElement(&element_scale));
    passes(
        "nconv_grouped",
        &judged(&emulate_grouped(&x, &w, &b, shape, &lens)),
    );
    fails_by_margin(
        "nconv_grouped",
        &judged(&emulate_grouped(&x, &w, &b, shape, &[shape.frames_in; 2])),
        "the padded frames read as input",
    );
}
