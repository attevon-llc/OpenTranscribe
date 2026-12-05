//! `topk_reference` against an independent oracle: a full comparator sort of each row.
//!
//! The values come from a small pool with NaN, ±inf and ±0.0 (see `draw`) so that ties, NaN
//! runs and rows with fewer selectable scores than `k` are common, not rare.

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use std::cmp::Ordering;

use ot_engine_gpu::GpuError;
use ot_engine_gpu::topk::{MAX_N, TopKResult, topk_reference};
use proptest::prelude::*;

/// Sort every row by score descending (IEEE equality, so -0.0 == +0.0), ties by lower index,
/// NaN dropped; take k; pad with (u32::MAX, -inf).
fn full_sort(scores: &[f32], q: usize, n: usize, k: usize) -> TopKResult {
    let mut ids = Vec::new();
    let mut out = Vec::new();
    for row in 0..q {
        let values = &scores[row * n..(row + 1) * n];
        let mut order: Vec<usize> = (0..n).filter(|&i| !values[i].is_nan()).collect();
        order.sort_by(|&a, &b| {
            values[b]
                .partial_cmp(&values[a])
                .unwrap_or(Ordering::Equal)
                .then(a.cmp(&b))
        });
        for rank in 0..k {
            match order.get(rank) {
                Some(&i) => {
                    ids.push(u32::try_from(i).unwrap());
                    out.push(values[i]);
                }
                None => {
                    ids.push(u32::MAX);
                    out.push(f32::NEG_INFINITY);
                }
            }
        }
    }
    TopKResult {
        ids,
        scores: out,
        k,
    }
}

/// The value pool: NaN, ±inf, ±0.0 and small integers make ties, NaN runs and rows with fewer
/// selectable scores than `k` common; one draw in eight is an arbitrary f32 bit pattern.
fn draw(state: &mut u64) -> f32 {
    *state = state
        .wrapping_mul(6_364_136_223_846_793_005)
        .wrapping_add(1_442_695_040_888_963_407);
    let bits = (*state >> 32) as u32;
    match bits % 8 {
        0 => f32::NAN,
        1 => f32::INFINITY,
        2 => f32::NEG_INFINITY,
        3 => 0.0,
        4 => -0.0,
        5 | 6 => f32::from((bits >> 8) as i8 % 4),
        _ => f32::from_bits(bits.rotate_left(13)),
    }
}

/// `q × n` values from a seed: proptest varies and shrinks the shape and the seed, and a
/// generated vector of 40 000 single-value strategies would take minutes per run in debug.
fn case() -> impl Strategy<Value = (usize, usize, usize, Vec<f32>)> {
    (1_usize..=8, 0_usize..=5000, 0_usize..=16, any::<u64>()).prop_map(|(q, n, k, seed)| {
        let mut state = seed;
        let scores = (0..q * n).map(|_| draw(&mut state)).collect();
        (q, n, k, scores)
    })
}

fn bits(scores: &[f32]) -> Vec<u32> {
    scores.iter().map(|s| s.to_bits()).collect()
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(256))]

    #[test]
    fn reference_matches_a_full_sort((q, n, k, scores) in case()) {
        let got = topk_reference(&scores, q, n, k).unwrap();
        let want = full_sort(&scores, q, n, k);
        prop_assert_eq!(got.k, k);
        prop_assert_eq!(&got.ids, &want.ids);
        prop_assert_eq!(bits(&got.scores), bits(&want.scores));
    }
}

#[test]
fn negative_zero_ties_with_positive_zero_and_keeps_its_bits() {
    let got = topk_reference(&[0.0, -0.0, 0.0], 1, 3, 3).unwrap();
    assert_eq!(got.ids, [0, 1, 2]);
    assert_eq!(bits(&got.scores), bits(&[0.0, -0.0, 0.0]));
}

#[test]
fn short_rows_and_nan_are_padded() {
    let got = topk_reference(&[f32::NAN, 1.0], 1, 2, 3).unwrap();
    assert_eq!(got.ids, [1, u32::MAX, u32::MAX]);
    assert_eq!(got.scores[1], f32::NEG_INFINITY);
}

#[test]
fn a_wrong_shape_is_refused() {
    let shape = topk_reference(&[1.0, 2.0, 3.0], 2, 2, 1);
    assert!(
        matches!(
            shape,
            Err(GpuError::Shape {
                what: "scores",
                len: 3,
                rows: 2,
                cols: 2
            })
        ),
        "{shape:?}"
    );
    let long = topk_reference(&[], 0, MAX_N + 1, 1);
    assert!(
        matches!(long, Err(GpuError::Limit { what: "n", .. })),
        "{long:?}"
    );
}
