//! Per-element error scales of the accumulating `nn` kernels, for
//! `ot_whisper::parity::Scale::PerElement` (the scaled-excess metric of K-1):
//! each element's error is judged against the sum of its terms' magnitudes.

use ot_whisper::reference::scale::layernorm_eps;

use super::conv::{ChannelNorm, channel_stats_over};
use super::embed::{EmbedInputs, EmbedShape, sums};

/// The scale of each output of `nembed_ln`: the layer norm's
/// `(|x - μ| + |μ|)·rstd·|w| + |b|` over the summed row; padded rows that the mask zeroes and
/// rejected rows (NaN, judged by bits) get 1.
#[must_use]
pub fn embed_ln(inputs: &EmbedInputs<'_>, shape: EmbedShape) -> Vec<f64> {
    let EmbedShape { seq, d, .. } = shape;
    let mut out = Vec::with_capacity(shape.batch * seq * d);
    for (r, sum) in sums(inputs, shape).into_iter().enumerate() {
        let padded = r % seq >= (inputs.lens[r / seq] as usize).min(seq);
        match sum {
            Some(sum) if !(padded && shape.mask_padded) => out.extend(layernorm_eps(
                &sum,
                d,
                inputs.w,
                inputs.b,
                f64::from(shape.eps),
            )),
            _ => out.extend(std::iter::repeat_n(1.0, d)),
        }
    }
    out
}

/// The scale of each output of `nconv_groupnorm_time`: `(|x - μ| + |μ|)·rstd·|w| + |b|` with the
/// channel's statistics over time.
#[must_use]
pub fn groupnorm_time(x: &[f32], w: &[f32], b: &[f32], shape: ChannelNorm) -> Vec<f64> {
    groupnorm_time_masked(x, w, b, shape, &vec![shape.frames; shape.batch])
}

/// [`groupnorm_time`] over the first `lens[g]` frames of item `g`; the padding's outputs are
/// exact zeros and get scale 1.
#[must_use]
pub fn groupnorm_time_masked(
    x: &[f32],
    w: &[f32],
    b: &[f32],
    shape: ChannelNorm,
    lens: &[usize],
) -> Vec<f64> {
    let ChannelNorm {
        batch,
        channels,
        frames,
        ..
    } = shape;
    let mut out = vec![1.0f64; x.len()];
    for (g, len) in lens.iter().enumerate().take(batch) {
        let valid = (*len).min(frames);
        for c in 0..channels {
            let (mean, rstd) = channel_stats_over(x, shape, g, c, valid);
            for t in 0..valid {
                let at = (g * frames + t) * channels + c;
                let centred = (f64::from(x[at]) - mean).abs() + mean.abs();
                out[at] = centred * rstd * f64::from(w[c]).abs() + f64::from(b[c]).abs();
            }
        }
    }
    out
}
