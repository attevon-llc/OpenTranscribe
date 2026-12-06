//! `nattn_flash_lens_*`: the kernel's tiled online softmax with FP16 probabilities, against the
//! plain reference. Planted: the length ignored (keys past it attended), the scale hard-coded to
//! Whisper's 1/8 on heads of 32.

use ot_nn::reference::attn::{LenAttention, masked};
use ot_whisper::parity::Scale;
use ot_whisper::reference::enc::round_f16;
use ot_whisper::reference::ops::dot;

use crate::{compare_halves, fails_by_margin, passes, values};

/// Keys per tile, as the kernel.
const KEY_TILE: usize = 64;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Flaw {
    None,
    LensIgnored,
    ScaleEighth,
}

/// The kernel's arithmetic with one of the planted flaws: [`tiled`] with every key valid
/// ([`Flaw::LensIgnored`]) or Whisper's scale ([`Flaw::ScaleEighth`]).
fn emulate(qkv: &[f32], lens: &[u32], shape: LenAttention, flaw: Flaw) -> Vec<f32> {
    let lens = if flaw == Flaw::LensIgnored {
        vec![shape.seq as u32; shape.batch]
    } else {
        lens.to_vec()
    };
    let scale = if flaw == Flaw::ScaleEighth {
        0.125
    } else {
        shape.scale
    };
    tiled(qkv, &lens, LenAttention { scale, ..shape }, |_, _, _| 0.0)
}

/// The kernel's arithmetic: FP32 scores times the scale plus `bias(head, query, key)` in FP32,
/// online softmax over 64-key tiles of the item's valid keys (tiles past it skipped),
/// probabilities rounded to FP16 into `P · V`, the output divided by the FP32 row sum and
/// rounded once. Shared with the relative-bias entry's emulation (`relattn.rs`).
pub(crate) fn tiled(
    qkv: &[f32],
    lens: &[u32],
    shape: LenAttention,
    bias: impl Fn(usize, usize, usize) -> f32,
) -> Vec<f32> {
    let LenAttention {
        batch,
        seq,
        d,
        head_dim,
        scale,
    } = shape;
    let row = |g: usize, t: usize| &qkv[(g * seq + t) * 3 * d..][..3 * d];
    let mut out = vec![0.0f32; batch * seq * d];
    for g in 0..batch {
        let valid = (lens[g] as usize).min(seq);
        if valid == 0 {
            continue;
        }
        for head in 0..d / head_dim {
            let cols = head * head_dim..(head + 1) * head_dim;
            for i in 0..seq {
                let q = &row(g, i)[cols.clone()];
                let (mut m, mut l) = (f32::NEG_INFINITY, 0.0f32);
                let mut o = vec![0.0f32; head_dim];
                for tile in (0..valid).step_by(KEY_TILE) {
                    let keys = tile..(tile + KEY_TILE).min(valid);
                    let scores: Vec<f32> = keys
                        .clone()
                        .map(|j| {
                            dot(q, &row(g, j)[d..2 * d][cols.clone()]) as f32 * scale
                                + bias(head, i, j)
                        })
                        .collect();
                    let next = scores.iter().copied().fold(m, f32::max);
                    let correction = (m - next).exp();
                    m = next;
                    l *= correction;
                    o.iter_mut().for_each(|a| *a *= correction);
                    for (s, j) in scores.iter().zip(keys) {
                        let p = (s - m).exp();
                        l += p;
                        let v = &row(g, j)[2 * d..][cols.clone()];
                        for (a, x) in o.iter_mut().zip(v) {
                            *a += round_f16(p) * x;
                        }
                    }
                }
                let dst = &mut out[(g * seq + i) * d..][cols.clone()];
                for (y, a) in dst.iter_mut().zip(&o) {
                    *y = round_f16(a / l);
                }
            }
        }
    }
    out
}

fn case(head_dim: usize) -> (Vec<f32>, Vec<u32>, LenAttention) {
    let shape = LenAttention {
        batch: 3,
        seq: 130,
        d: 2 * head_dim,
        head_dim,
        scale: LenAttention::default_scale(head_dim),
    };
    let qkv = values(shape.batch * shape.seq * 3 * shape.d, 7, 3.0, 0.0);
    (qkv, vec![130, 65, 9], shape)
}

#[test]
fn the_kernel_arithmetic_passes_and_an_ignored_length_fails() {
    for (head_dim, kernel) in [(64, "nattn_flash_lens_h64"), (32, "nattn_flash_lens_h32")] {
        let (qkv, lens, shape) = case(head_dim);
        let want = masked(&qkv, &lens, shape);
        let got = emulate(&qkv, &lens, shape, Flaw::None);
        passes(kernel, &compare_halves(&got, &want, Scale::Plain));
        let flawed = emulate(&qkv, &lens, shape, Flaw::LensIgnored);
        fails_by_margin(
            kernel,
            &compare_halves(&flawed, &want, Scale::Plain),
            "keys past the length attended",
        );
    }
}

#[test]
fn whispers_scale_on_heads_of_32_fails() {
    let (qkv, lens, shape) = case(32);
    let want = masked(&qkv, &lens, shape);
    let flawed = emulate(&qkv, &lens, shape, Flaw::ScaleEighth);
    fails_by_margin(
        "nattn_flash_lens_h32",
        &compare_halves(&flawed, &want, Scale::Plain),
        "scale 1/8 on heads of 32",
    );
}
