//! Per-element error scales of the accumulating `nn` kernels, for
//! `ot_whisper::parity::Scale::PerElement` (the scaled-excess metric of K-1, WN plan section 3.2):
//! each element's error is judged against the sum of its terms' magnitudes.

use ot_whisper::reference::scale::layernorm_eps;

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
