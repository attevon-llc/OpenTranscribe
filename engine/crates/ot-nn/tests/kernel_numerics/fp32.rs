//! The FP32 mode's kernels (lane RF-E4) in their arithmetic against the unrounded references,
//! judged in FP32. The defect each must catch is the one the mode exists to remove: a value
//! rounded to FP16 where the kernel stores it. Planted besides: the residual left out of the
//! layer norm, the tanh GELU, a gather of the wrong precision's row, DeBERTa's flipped index.

use ot_nn::reference::deberta::{RelPositions, RelScores, probabilities};
use ot_nn::reference::embed::{EmbedInputs, EmbedShape, embed_ln_f32, sums};
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::enc::round_f16;
use ot_whisper::reference::ops::{add_inplace, gelu_erf, layer_norm_eps};

use crate::relattn::{Flaw, emulate as emulate_rel};
use crate::{fails_by_margin, passes, values};

fn compare(got: &[f32], want: &[f32]) -> ot_whisper::parity::Agreement {
    compare_f32(got, want).unwrap()
}

/// Values that are not FP16 values, as the FP32 leg makes them.
fn values32(len: usize, seed: u32, scale: f32, offset: f32) -> Vec<f32> {
    values(len, seed, scale, offset)
        .into_iter()
        .enumerate()
        .map(|(i, v)| v + scale * 1e-3 * ((i as f32) * 0.37 + seed as f32).sin())
        .collect()
}

/// A layer norm in the kernels' FP32 arithmetic: the mean, then the centred sum of squares,
/// each summed in FP32, `1 / sqrt(var + eps)`, `(x - mean) · rstd · w + b`, stored by `store`.
fn layer_norm32(
    x: &[f32],
    d: usize,
    (w, b): (&[f32], &[f32]),
    eps: f32,
    store: fn(f32) -> f32,
) -> Vec<f32> {
    let mut out = Vec::with_capacity(x.len());
    for row in x.chunks_exact(d) {
        let mean = row.iter().sum::<f32>() / d as f32;
        let var = row.iter().map(|v| (v - mean) * (v - mean)).sum::<f32>() / d as f32;
        let rstd = 1.0 / (var + eps).sqrt();
        out.extend(
            row.iter()
                .zip(w.iter().zip(b))
                .map(|(v, (w, b))| store((v - mean) * rstd * w + b)),
        );
    }
    out
}

#[test]
fn the_fp32_layer_norm_passes_and_fp16_storage_or_a_missing_residual_fails() {
    let kernel = "nf32_add_layernorm";
    let (rows, d, eps) = (64, 768, 1e-7f32);
    let x = values32(rows * d, 31, 3.0, 0.2);
    let dx = values32(rows * d, 32, 2.0, 0.0);
    let (w, b) = (values32(d, 33, 0.3, 1.0), values32(d, 34, 0.2, 0.0));
    let mut sum = x.clone();
    add_inplace(&mut sum, &dx);
    let want = layer_norm_eps(&sum, d, &w, &b, f64::from(eps));
    passes(
        kernel,
        &compare(&layer_norm32(&sum, d, (&w, &b), eps, |v| v), &want),
    );
    fails_by_margin(
        kernel,
        &compare(&layer_norm32(&sum, d, (&w, &b), eps, round_f16), &want),
        "the norm rounded to FP16",
    );
    fails_by_margin(
        kernel,
        &compare(&layer_norm32(&x, d, (&w, &b), eps, |v| v), &want),
        "the residual left out",
    );
}

#[test]
fn the_fp32_gelu_passes_and_fp16_storage_or_the_tanh_form_fails() {
    let kernel = "nf32_gelu_erf";
    let x: Vec<f32> = (0..1 << 16)
        .map(|i| -12.0 + 24.0 * i as f32 / 65_536.0)
        .collect();
    let want: Vec<f32> = x.iter().map(|v| gelu_erf(*v)).collect();
    let erf32 = |v: f32| libm::erff(v * std::f32::consts::FRAC_1_SQRT_2);
    let exact: Vec<f32> = x.iter().map(|v| v * 0.5 * (1.0 + erf32(*v))).collect();
    passes(kernel, &compare(&exact, &want));
    let rounded: Vec<f32> = exact.iter().map(|v| round_f16(*v)).collect();
    fails_by_margin(kernel, &compare(&rounded, &want), "rounded to FP16");
    let c = (2.0f32 / std::f32::consts::PI).sqrt();
    let tanh: Vec<f32> = x
        .iter()
        .map(|v| 0.5 * v * (1.0 + (c * (v + 0.044_715 * v * v * v)).tanh()))
        .collect();
    fails_by_margin(kernel, &compare(&tanh, &want), "the tanh approximation");
}

#[test]
fn the_fp32_embedding_passes_and_fp16_storage_fails() {
    let kernel = "nembed_ln_f32";
    let (batch, seq, d, vocab) = (3, 64, 256, 300);
    let ids: Vec<i32> = (0..batch * seq)
        .map(|i| ((i * 37 + 11) % vocab) as i32)
        .collect();
    let lens = [64u32, 20, 1];
    let word = values32(vocab * d, 35, 0.5, 0.0);
    let (w, b) = (values32(d, 36, 0.3, 1.0), values32(d, 37, 0.2, 0.0));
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
    let shape = EmbedShape {
        batch,
        seq,
        d,
        pos_offset: 0,
        pad_position: None,
        eps: 1e-7,
        mask_padded: true,
    };
    let want = embed_ln_f32(&inputs, shape);
    let run = |store: fn(f32) -> f32| -> Vec<f32> {
        sums(&inputs, shape)
            .into_iter()
            .enumerate()
            .flat_map(|(r, sum)| {
                let padded = r % seq >= lens[r / seq] as usize;
                match sum {
                    Some(_) if padded => vec![0.0; d],
                    Some(sum) => layer_norm32(&sum, d, (&w, &b), 1e-7, store),
                    None => vec![f32::NAN; d],
                }
            })
            .collect()
    };
    passes(kernel, &compare(&run(|v| v), &want));
    fails_by_margin(kernel, &compare(&run(round_f16), &want), "rounded to FP16");
}

#[test]
fn the_fp32_probabilities_pass_and_fp16_storage_or_a_flipped_index_fails() {
    let kernel = "nattn_deberta_rel_f32";
    let positions = RelPositions::DEBERTA_V3;
    let shape = RelScores {
        batch: 2,
        heads: 2,
        seq: 300,
        span2: 2 * positions.span(),
        scale: RelScores::default_scale(64),
    };
    let rows = shape.batch * shape.heads * shape.seq;
    let terms = (
        values32(rows * shape.seq, 38, 40.0, 0.0),
        values32(rows * shape.span2, 39, 30.0, 0.0),
        values32(rows * shape.span2, 40, 30.0, 0.0),
    );
    let terms = (&terms.0[..], &terms.1[..], &terms.2[..]);
    let table = positions.index_table(shape.seq);
    let lens = [300, 171];
    let want = probabilities(terms, &table, &lens, shape);
    let run = |flaw, store| emulate_rel(terms, &table, &lens, shape, (flaw, store));
    passes(kernel, &compare(&run(Flaw::None, |v| v), &want));
    fails_by_margin(
        kernel,
        &compare(&run(Flaw::None, round_f16), &want),
        "probabilities rounded to FP16",
    );
    fails_by_margin(
        kernel,
        &compare(&run(Flaw::IndexSignFlipped, |v| v), &want),
        "relative index of j - i",
    );
}
