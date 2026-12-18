//! Host references of the `nconv` kernels: the 1-D im2col, the per-channel group norm over time
//! and the grouped positional convolution of wav2vec2. Activations channel-last
//! `[batch · frames, channels]`, weights tap-major `w[o][j · c_in + c]`.

use ot_whisper::reference::enc::round_f16;

/// A 1-D convolution's geometry for `nconv_im2col1d`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Conv1d {
    /// Items.
    pub batch: usize,
    /// Input channels (1 for the waveform).
    pub c_in: usize,
    /// Input frames per item.
    pub frames_in: usize,
    /// Kernel width.
    pub k: usize,
    /// Stride.
    pub stride: usize,
    /// Zero padding on each side.
    pub pad: usize,
}

impl Conv1d {
    /// Output frames per item, `floor((frames_in + 2 · pad - k) / stride) + 1` (`nn.Conv1d`);
    /// 0 when the padded input is shorter than the kernel or the stride is 0.
    #[must_use]
    pub fn frames_out(&self) -> usize {
        let padded = self.frames_in + 2 * self.pad;
        if padded < self.k || self.stride == 0 {
            0
        } else {
            (padded - self.k) / self.stride + 1
        }
    }
}

/// `nconv_im2col1d`: `cols[(g, t)][j · c_in + c] = x[g][t · stride + j - pad][c]`, zero outside.
#[must_use]
pub fn im2col1d(x: &[f32], shape: Conv1d) -> Vec<f32> {
    let Conv1d {
        batch,
        c_in,
        frames_in,
        k,
        stride,
        pad,
    } = shape;
    let frames_out = shape.frames_out();
    let mut cols = vec![0.0f32; batch * frames_out * k * c_in];
    for g in 0..batch {
        for t in 0..frames_out {
            for j in 0..k {
                let Some(src) = (t * stride + j).checked_sub(pad).filter(|s| *s < frames_in) else {
                    continue;
                };
                let dst = ((g * frames_out + t) * k + j) * c_in;
                cols[dst..dst + c_in].copy_from_slice(&x[(g * frames_in + src) * c_in..][..c_in]);
            }
        }
    }
    cols
}

/// A per-channel group norm over time, `GroupNorm(channels, channels)`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ChannelNorm {
    /// Items.
    pub batch: usize,
    /// Channels, each its own group.
    pub channels: usize,
    /// Frames per item.
    pub frames: usize,
    /// The epsilon (`GroupNorm`'s default 1e-5).
    pub eps: f32,
}

/// The mean and `1 / sqrt(var + eps)` (biased variance) of channel `c` of item `g`, in `f64`.
#[must_use]
pub fn channel_stats(x: &[f32], shape: ChannelNorm, g: usize, c: usize) -> (f64, f64) {
    channel_stats_over(x, shape, g, c, shape.frames)
}

/// [`channel_stats`] over the first `valid` frames of the item only (the rest is padding).
#[must_use]
pub(crate) fn channel_stats_over(
    x: &[f32],
    shape: ChannelNorm,
    g: usize,
    c: usize,
    valid: usize,
) -> (f64, f64) {
    let ChannelNorm { channels, .. } = shape;
    let at = |t: usize| f64::from(x[(g * shape.frames + t) * channels + c]);
    let n = valid.max(1) as f64;
    let mean = (0..valid).map(at).sum::<f64>() / n;
    let var = (0..valid).map(|t| (at(t) - mean).powi(2)).sum::<f64>() / n;
    (mean, 1.0 / (var + f64::from(shape.eps)).sqrt())
}

/// `nconv_groupnorm_time`: each channel of each item normalised over its frames, `· w[c] + b[c]`,
/// rounded once to FP16.
#[must_use]
pub fn groupnorm_time(x: &[f32], w: &[f32], b: &[f32], shape: ChannelNorm) -> Vec<f32> {
    groupnorm_time_masked(x, w, b, shape, &vec![shape.frames; shape.batch])
}

/// [`groupnorm_time`] over the first `lens[g]` frames of item `g` (clamped to the item's
/// frames): the statistics take no frame past it and the output there is zero.
#[must_use]
pub fn groupnorm_time_masked(
    x: &[f32],
    w: &[f32],
    b: &[f32],
    shape: ChannelNorm,
    lens: &[usize],
) -> Vec<f32> {
    groupnorm_time_map((x, w, b), shape, lens, round_f16)
}

/// [`groupnorm_time`] rounded to FP32 only: `nn.GroupNorm(channels, channels)` of the FP32
/// model (the wav2vec2 host reference in `ot-encoder`).
#[must_use]
pub fn groupnorm_time_f32(x: &[f32], w: &[f32], b: &[f32], shape: ChannelNorm) -> Vec<f32> {
    groupnorm_time_map((x, w, b), shape, &vec![shape.frames; shape.batch], |v| v)
}

fn groupnorm_time_map(
    (x, w, b): (&[f32], &[f32], &[f32]),
    shape: ChannelNorm,
    lens: &[usize],
    round: impl Fn(f32) -> f32,
) -> Vec<f32> {
    let ChannelNorm {
        batch,
        channels,
        frames,
        ..
    } = shape;
    let mut out = vec![0.0f32; x.len()];
    for (g, len) in lens.iter().enumerate().take(batch) {
        let valid = (*len).min(frames);
        for c in 0..channels {
            let (mean, rstd) = channel_stats_over(x, shape, g, c, valid);
            for t in 0..valid {
                let at = (g * frames + t) * channels + c;
                let v = (f64::from(x[at]) - mean) * rstd * f64::from(w[c]) + f64::from(b[c]);
                out[at] = round(v as f32);
            }
        }
    }
    out
}

/// The grouped convolution of wav2vec2's positional embedding.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct GroupedConv {
    /// Items.
    pub batch: usize,
    /// Channels in and out.
    pub channels: usize,
    /// Groups; `channels / groups` channels each.
    pub groups: usize,
    /// Input frames per item.
    pub frames_in: usize,
    /// Kernel width.
    pub k: usize,
    /// Zero padding on each side.
    pub pad: usize,
}

impl GroupedConv {
    /// Channels per group.
    #[must_use]
    pub fn group_channels(&self) -> usize {
        self.channels / self.groups.max(1)
    }

    /// Output frames: `frames_in + 2 · pad - k + 1`, less the last frame when `k` is even
    /// (`Wav2Vec2SamePadLayer`); 0 when the padded input is shorter than the kernel.
    #[must_use]
    pub fn frames_out(&self) -> usize {
        let full = (self.frames_in + 2 * self.pad + 1).saturating_sub(self.k);
        if self.k.is_multiple_of(2) {
            full.saturating_sub(1)
        } else {
            full
        }
    }
}

/// The `f64` value and the error scale `Σ|x·w| + |b|` of output `(g, t, o)`, input frames at or
/// past `valid` read as zero.
fn grouped_term(
    (x, w, b): (&[f32], &[f32], &[f32]),
    shape: GroupedConv,
    (g, t, o): (usize, usize, usize),
    valid: usize,
) -> (f64, f64) {
    let GroupedConv {
        channels,
        frames_in,
        k,
        pad,
        ..
    } = shape;
    let valid = valid.min(frames_in);
    let cg = shape.group_channels();
    let grp = o / cg;
    let (mut sum, mut scale) = (f64::from(b[o]), f64::from(b[o]).abs());
    for j in 0..k {
        let Some(src) = (t + j).checked_sub(pad).filter(|s| *s < valid) else {
            continue;
        };
        let xs = &x[(g * frames_in + src) * channels + grp * cg..][..cg];
        let ws = &w[(o * k + j) * cg..][..cg];
        for (a, c) in xs.iter().zip(ws) {
            let term = f64::from(*a) * f64::from(*c);
            sum += term;
            scale += term.abs();
        }
    }
    (sum, scale)
}

/// `nconv_grouped`: the grouped convolution with its bias, rounded once to FP16,
/// `[batch · frames_out, channels]`.
#[must_use]
pub fn grouped(x: &[f32], w: &[f32], b: &[f32], shape: GroupedConv) -> Vec<f32> {
    grouped_masked(x, w, b, shape, &vec![shape.frames_in; shape.batch])
}

/// [`grouped`] with input frames at or past `lens[g]` of item `g` read as zero.
#[must_use]
pub fn grouped_masked(
    x: &[f32],
    w: &[f32],
    b: &[f32],
    shape: GroupedConv,
    lens: &[usize],
) -> Vec<f32> {
    grouped_map((x, w, b), shape, lens, |sum, _| round_f16(sum as f32))
}

/// [`grouped`] rounded to FP32 only: the grouped `nn.Conv1d` of the FP32 model (the wav2vec2
/// host reference in `ot-encoder`).
#[must_use]
pub fn grouped_f32(x: &[f32], w: &[f32], b: &[f32], shape: GroupedConv) -> Vec<f32> {
    grouped_map(
        (x, w, b),
        shape,
        &vec![shape.frames_in; shape.batch],
        |sum, _| sum as f32,
    )
}

/// The error scale `Σ|x·w| + |b|` of every output of [`grouped`].
#[must_use]
pub fn grouped_scale(x: &[f32], w: &[f32], b: &[f32], shape: GroupedConv) -> Vec<f64> {
    grouped_scale_masked(x, w, b, shape, &vec![shape.frames_in; shape.batch])
}

/// [`grouped_scale`] of [`grouped_masked`].
#[must_use]
pub fn grouped_scale_masked(
    x: &[f32],
    w: &[f32],
    b: &[f32],
    shape: GroupedConv,
    lens: &[usize],
) -> Vec<f64> {
    grouped_map((x, w, b), shape, lens, |_, scale| scale)
}

fn grouped_map<T>(
    (x, w, b): (&[f32], &[f32], &[f32]),
    shape: GroupedConv,
    lens: &[usize],
    pick: impl Fn(f64, f64) -> T,
) -> Vec<T> {
    let frames_out = shape.frames_out();
    let mut out = Vec::with_capacity(shape.batch * frames_out * shape.channels);
    for (g, len) in lens.iter().enumerate().take(shape.batch) {
        for t in 0..frames_out {
            for o in 0..shape.channels {
                let (sum, scale) = grouped_term((x, w, b), shape, (g, t, o), *len);
                out.push(pick(sum, scale));
            }
        }
    }
    out
}
