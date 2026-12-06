//! Host reference of `nembed_ln`: the embedding sum of `BertEmbeddings` (and its RoBERTa and
//! DeBERTa-v2 variants), layer-normalised and rounded once to FP16 (or kept in FP32,
//! `nembed_ln_f32`).

use ot_whisper::reference::enc::round_f16;
use ot_whisper::reference::ops::layer_norm_eps;

/// One `nembed_ln` call: `batch` items of `seq` tokens, rows of `d`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EmbedShape {
    /// Items.
    pub batch: usize,
    /// Tokens per item, padding included.
    pub seq: usize,
    /// Model width, even.
    pub d: usize,
    /// Position of token 0 of an item: 0 for BERT, `padding_idx + 1` for RoBERTa / XLM-R.
    pub pos_offset: i32,
    /// The position a padded token takes: `None` keeps `t + pos_offset` (BERT), `Some(p)` is
    /// RoBERTa's `padding_idx`.
    pub pad_position: Option<i32>,
    /// The layer norm's epsilon (`layer_norm_eps`).
    pub eps: f32,
    /// Zero padded rows after the norm (DeBERTa-v2 multiplies by the attention mask).
    pub mask_padded: bool,
}

/// The inputs and tables of one call, as FP32 holding FP16 values for the tables.
#[derive(Debug, Clone, Copy)]
pub struct EmbedInputs<'a> {
    /// Token ids, `[batch · seq]`.
    pub ids: &'a [i32],
    /// Valid tokens per item, `[batch]` (clamped to `seq`).
    pub lens: &'a [u32],
    /// Token type ids, `[batch · seq]`; `None` is type 0 everywhere.
    pub type_ids: Option<&'a [i32]>,
    /// Word table `[vocab, d]`.
    pub word: &'a [f32],
    /// Position table `[positions, d]`, if the model adds positions to its input.
    pub pos: Option<&'a [f32]>,
    /// Token type table `[types, d]`, if the model has token types.
    pub types: Option<&'a [f32]>,
    /// Layer norm weight `[d]`.
    pub w: &'a [f32],
    /// Layer norm bias `[d]`.
    pub b: &'a [f32],
}

/// Row `index` of a `[rows, d]` table, if it has one.
fn row(table: &[f32], index: i32, d: usize) -> Option<&[f32]> {
    let index = usize::try_from(index).ok()?;
    table.get(index * d..(index + 1) * d)
}

/// The summed embedding rows before the norm, `[batch · seq, d]`, in FP32 in
/// `BertEmbeddings`' order (word + token type, then + position); `None` for a row whose id,
/// type or position is outside its table.
#[must_use]
pub fn sums(inputs: &EmbedInputs<'_>, shape: EmbedShape) -> Vec<Option<Vec<f32>>> {
    let EmbedShape { seq, d, .. } = shape;
    (0..shape.batch * seq)
        .map(|r| {
            let (g, t) = (r / seq, r % seq);
            let valid = t < (inputs.lens[g] as usize).min(seq);
            let word = row(inputs.word, inputs.ids[r], d)?;
            let mut sum = word.to_vec();
            if let Some(types) = inputs.types {
                let kind = inputs.type_ids.map_or(0, |ids| ids[r]);
                for (s, v) in sum.iter_mut().zip(row(types, kind, d)?) {
                    *s += *v;
                }
            }
            if let Some(pos) = inputs.pos {
                let position = match shape.pad_position {
                    Some(pad) if !valid => pad,
                    _ => i32::try_from(t).ok()? + shape.pos_offset,
                };
                for (s, v) in sum.iter_mut().zip(row(pos, position, d)?) {
                    *s += *v;
                }
            }
            Some(sum)
        })
        .collect()
}

/// `nembed_ln`: each summed row layer-normalised (`f64` statistics), zeroed when padded and
/// `mask_padded`, rounded once to FP16; a row [`sums`] rejects is NaN.
#[must_use]
pub fn embed_ln(inputs: &EmbedInputs<'_>, shape: EmbedShape) -> Vec<f32> {
    normalised(inputs, shape, round_f16)
}

/// `nembed_ln_f32`: [`embed_ln`] with no rounding (the FP32 mode).
#[must_use]
pub fn embed_ln_f32(inputs: &EmbedInputs<'_>, shape: EmbedShape) -> Vec<f32> {
    normalised(inputs, shape, |v| v)
}

fn normalised(inputs: &EmbedInputs<'_>, shape: EmbedShape, store: fn(f32) -> f32) -> Vec<f32> {
    let EmbedShape { seq, d, .. } = shape;
    let mut out = Vec::with_capacity(shape.batch * seq * d);
    for (r, sum) in sums(inputs, shape).into_iter().enumerate() {
        let (g, t) = (r / seq, r % seq);
        let padded = t >= (inputs.lens[g] as usize).min(seq);
        match sum {
            None => out.extend(std::iter::repeat_n(f32::NAN, d)),
            Some(_) if padded && shape.mask_padded => out.extend(std::iter::repeat_n(0.0, d)),
            Some(sum) => out.extend(
                layer_norm_eps(&sum, d, inputs.w, inputs.b, f64::from(shape.eps))
                    .into_iter()
                    .map(store),
            ),
        }
    }
    out
}
