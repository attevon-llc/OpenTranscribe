//! The relative-position entries' arithmetic against their references, and the planted defects
//! of the kernel's specification: MPNet's bucket sign flipped (keys after the query read the buckets of
//! keys before it), DeBERTa's p2c term read transposed (the query's row of `k·pqᵀ` instead of
//! the key's) and DeBERTa's relative index taken for `j - i`.

use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::deberta::{RelPositions, RelScores, probabilities};
use ot_nn::reference::relbias::{self, BUCKETS};
use ot_whisper::parity::Scale;
use ot_whisper::reference::enc::round_f16;

use crate::attn::tiled;
use crate::{compare_halves, fails_by_margin, passes, values};

#[test]
fn mpnet_bias_passes_and_a_flipped_bucket_sign_fails() {
    let kernel = "nattn_flash_relbias_h64";
    let shape = LenAttention {
        batch: 2,
        seq: 150,
        d: 128,
        head_dim: 64,
        scale: LenAttention::default_scale(64),
    };
    let qkv = values(shape.batch * shape.seq * 3 * shape.d, 11, 3.0, 0.0);
    let table = values(2 * BUCKETS, 12, 2.0, 0.0);
    let lens = [150, 97];
    let want = relbias::attention(&qkv, &lens, &table, shape);
    let bias = |flip: bool| {
        let table = &table;
        move |head: usize, query: usize, key: usize| {
            let bucket = if flip {
                relbias::bucket(key, query)
            } else {
                relbias::bucket(query, key)
            };
            table[head * BUCKETS + bucket]
        }
    };
    passes(
        kernel,
        &compare_halves(&tiled(&qkv, &lens, shape, bias(false)), &want, Scale::Plain),
    );
    fails_by_margin(
        kernel,
        &compare_halves(&tiled(&qkv, &lens, shape, bias(true)), &want, Scale::Plain),
        "bucket sign flipped",
    );
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Flaw {
    None,
    P2cTransposed,
    IndexSignFlipped,
}

/// `nattn_deberta_rel`'s arithmetic: the three terms summed in FP32 in the kernel's order,
/// times the scale; the FP32 maximum, `exp`, FP32 sum and division; each probability
/// stored by `store` (rounded to FP16, or kept in FP32 for `nattn_deberta_rel_f32`); padded
/// query rows `1 / seq`.
pub(crate) fn emulate(
    (scores, c2p, p2c): (&[f32], &[f32], &[f32]),
    table: &[u32],
    lens: &[u32],
    shape: RelScores,
    (flaw, store): (Flaw, fn(f32) -> f32),
) -> Vec<f32> {
    let RelScores {
        batch,
        heads,
        seq,
        span2,
        scale,
    } = shape;
    let mut out = vec![0.0f32; batch * heads * seq * seq];
    for (g, len) in lens.iter().enumerate() {
        let valid = (*len as usize).min(seq);
        for h in 0..heads {
            let gh = g * heads + h;
            for i in 0..seq {
                let row = &mut out[(gh * seq + i) * seq..][..seq];
                if i >= valid {
                    row.fill(store(1.0 / seq as f32));
                    continue;
                }
                let logits: Vec<f32> = (0..valid)
                    .map(|j| {
                        let c = if flaw == Flaw::IndexSignFlipped {
                            table[j + seq - 1 - i]
                        } else {
                            table[i + seq - 1 - j]
                        } as usize;
                        let p2c_row = if flaw == Flaw::P2cTransposed { i } else { j };
                        (scores[(gh * seq + i) * seq + j]
                            + c2p[(gh * seq + i) * span2 + c]
                            + p2c[(gh * seq + p2c_row) * span2 + c])
                            * scale
                    })
                    .collect();
                let max = logits.iter().copied().fold(f32::NEG_INFINITY, f32::max);
                let exps: Vec<f32> = logits.iter().map(|s| (s - max).exp()).collect();
                let total: f32 = exps.iter().sum();
                for (p, e) in row.iter_mut().zip(&exps) {
                    *p = store(e / total);
                }
            }
        }
    }
    out
}

#[test]
fn deberta_terms_pass_and_a_transposed_p2c_or_flipped_index_fails() {
    let kernel = "nattn_deberta_rel";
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
        values(rows * shape.seq, 21, 40.0, 0.0),
        values(rows * shape.span2, 22, 30.0, 0.0),
        values(rows * shape.span2, 23, 30.0, 0.0),
    );
    let terms = (&terms.0[..], &terms.1[..], &terms.2[..]);
    let table = positions.index_table(shape.seq);
    let lens = [300, 171];
    let want = probabilities(terms, &table, &lens, shape);
    let run = |flaw| emulate(terms, &table, &lens, shape, (flaw, round_f16));
    passes(
        kernel,
        &compare_halves(&run(Flaw::None), &want, Scale::Plain),
    );
    fails_by_margin(
        kernel,
        &compare_halves(&run(Flaw::P2cTransposed), &want, Scale::Plain),
        "p2c read from the query's row (transposed)",
    );
    fails_by_margin(
        kernel,
        &compare_halves(&run(Flaw::IndexSignFlipped), &want, Scale::Plain),
        "relative index of j - i",
    );
}
