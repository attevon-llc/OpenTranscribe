//! The tiled online softmax against the plain softmax attention.

use super::*;
use crate::parity::compare_f32;

/// Deterministic values in about [-scale, scale), FP16-exact.
fn values(len: usize, seed: u32, scale: f32) -> Vec<f32> {
    (0..len)
        .map(|i| {
            let t = (i as f32 + 1.0) * 0.618_034 * (seed as f32 + 1.0);
            round_f16(scale * (t.sin() * 1.7).sin())
        })
        .collect()
}

fn max_abs_difference(a: &[f32], b: &[f32]) -> f32 {
    assert!(!a.is_empty(), "nothing to compare");
    assert_eq!(a.len(), b.len());
    a.iter()
        .zip(b)
        .map(|(x, y)| (x - y).abs())
        .fold(0.0, f32::max)
}

#[test]
fn the_tiled_softmax_equals_the_plain_one_including_a_partial_last_tile() {
    // 100 keys: one full tile and one of 36, whose last 28 slots are masked.
    let shape = EncAttention {
        batch: 2,
        frames: 100,
        d: 128,
    };
    let qkv = values(shape.batch * shape.frames * 3 * shape.d, 1, 3.0);
    let (a, b) = (plain(&qkv, shape), tiled(&qkv, shape, Probabilities::Fp32));
    assert_eq!(a.len(), shape.batch * shape.frames * shape.d);
    assert!(
        max_abs_difference(&a, &b) < 1e-6,
        "{}",
        max_abs_difference(&a, &b)
    );
}

#[test]
fn whispers_1500_positions_leave_28_keys_in_the_last_tile() {
    assert_eq!(1500 % KEY_TILE, 28);
    let shape = EncAttention {
        batch: 1,
        frames: 1500,
        d: 64,
    };
    let qkv = values(shape.frames * 3 * shape.d, 2, 2.0);
    let (a, b) = (plain(&qkv, shape), tiled(&qkv, shape, Probabilities::Fp32));
    assert!(
        max_abs_difference(&a, &b) < 1e-6,
        "{}",
        max_abs_difference(&a, &b)
    );
}

#[test]
fn a_single_tile_with_one_key_returns_that_value() {
    let shape = EncAttention {
        batch: 1,
        frames: 1,
        d: 64,
    };
    let qkv = values(3 * 64, 3, 1.0);
    assert_eq!(tiled(&qkv, shape, Probabilities::Fp32), qkv[128..].to_vec());
}

#[test]
fn fp16_probabilities_stay_inside_the_fused_tolerance() {
    // Peaked scores (scale 6) make the FP16 rounding of P matter; the kernel's arithmetic must
    // still be inside the plan's fused class, relative L2 2e-3, against the FP32 oracle.
    let shape = EncAttention {
        batch: 1,
        frames: 300,
        d: 128,
    };
    let qkv = values(shape.frames * 3 * shape.d, 4, 6.0);
    let (a, b) = (plain(&qkv, shape), tiled(&qkv, shape, Probabilities::Fp16));
    let agreement = compare_f32(&b, &a).unwrap();
    assert!(agreement.rel_l2 < 2e-3, "{}", agreement.rel_l2);
    assert!(agreement.rel_l2 > 0.0, "FP16 rounding must be visible");
}
