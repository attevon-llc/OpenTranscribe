//! The encoder glue references against [`super::ops`] and hand-built expectations.

use super::*;
use crate::xkv::{Half, XkvLayout};

/// Deterministic FP16 values in about [-scale, scale).
fn values(len: usize, seed: u32, scale: f32) -> Vec<f32> {
    (0..len)
        .map(|i| {
            let t = (i as f32 + 1.0) * 0.618_034 * (seed as f32 + 1.0);
            round_f16(scale * (t.sin() * 1.7).sin())
        })
        .collect()
}

#[test]
fn im2col1_is_tap_major_and_per_window() {
    // 2 windows, 2 mels, 3 frames. Window g, mel c, frame t holds 100 g + 10 c + t + 1.
    let (n_mels, frames) = (2, 3);
    let mel: Vec<f32> = (0..2)
        .flat_map(|g| {
            (0..n_mels)
                .flat_map(move |c| (0..frames).map(move |t| (100 * g + 10 * c + t + 1) as f32))
        })
        .collect();
    let x = im2col1(&mel, n_mels, frames);
    assert_eq!(x.len(), 2 * frames * 3 * n_mels);
    // Window 1, frame 0: tap 0 is padding, tap 1 is frame 0, tap 2 is frame 1; channels inside.
    let row = &x[(frames) * 3 * n_mels..][..3 * n_mels];
    assert_eq!(row, &[0.0, 0.0, 101.0, 111.0, 102.0, 112.0]);
    for g in 0..2 {
        let window = &mel[g * n_mels * frames..][..n_mels * frames];
        let rows = &x[g * frames * 3 * n_mels..][..frames * 3 * n_mels];
        assert_eq!(rows, ops::im2col_conv1(window, n_mels, frames).as_slice());
    }
}

#[test]
fn im2col2_halves_the_frames_per_window() {
    let (frames, d) = (5, 2);
    let h1: Vec<f32> = (0..2 * frames * d).map(|i| i as f32 + 1.0).collect();
    let x = im2col2(&h1, frames, d);
    let positions = frames.div_ceil(2);
    assert_eq!(x.len(), 2 * positions * 3 * d);
    for g in 0..2 {
        let window = &h1[g * frames * d..][..frames * d];
        let rows = &x[g * positions * 3 * d..][..positions * 3 * d];
        assert_eq!(rows, ops::im2col_conv2(window, frames, d).as_slice());
    }
}

#[test]
fn add_pos_rounds_each_sum_once_and_repeats_the_table_per_window() {
    let (d, period) = (4, 3);
    let mut x = values(2 * period * d, 1, 2.0);
    let pos = values(period * d, 2, 1.0);
    let before = x.clone();
    add_pos(&mut x, &pos, d, period);
    for (i, value) in x.iter().enumerate() {
        let p = pos[(i / d % period) * d + i % d];
        assert_eq!(*value, round_f16(before[i] + p), "element {i}");
    }
    assert_ne!(x, before);
}

#[test]
fn layernorm_is_the_op_rounded_to_fp16() {
    let d = 8;
    let (x, w, b) = (values(3 * d, 3, 4.0), values(d, 4, 1.0), values(d, 5, 0.5));
    let got = layernorm(&x, d, &w, &b);
    let want: Vec<f32> = ops::layer_norm(&x, d, &w, &b)
        .into_iter()
        .map(round_f16)
        .collect();
    assert_eq!(got, want);
}

#[test]
fn add_layernorm_rounds_the_residual_then_normalises_into_the_delta() {
    let d = 8;
    let (mut x, mut dx) = (values(2 * d, 6, 3.0), values(2 * d, 7, 3.0));
    let (w, b) = (values(d, 8, 1.0), values(d, 9, 0.5));
    let residual: Vec<f32> = x.iter().zip(&dx).map(|(a, c)| round_f16(a + c)).collect();
    add_layernorm(&mut x, &mut dx, d, (&w, &b));
    assert_eq!(x, residual);
    assert_eq!(dx, layernorm(&residual, d, &w, &b));
}

#[test]
fn fill_bias_writes_the_first_columns_and_keeps_the_rest() {
    let mut y = vec![-1.0; 2 * 5];
    fill_bias(&mut y, 5, &[1.0, 2.0, 3.0]);
    assert_eq!(y, [1.0, 2.0, 3.0, -1.0, -1.0, 1.0, 2.0, 3.0, -1.0, -1.0]);
}

#[test]
fn xkv_pack_puts_each_window_in_its_slot() {
    let layout = XkvLayout {
        slots: 3,
        layers: 2,
        heads: 2,
        frames: 3,
        head_dim: 64,
    };
    let d = layout.heads * layout.head_dim;
    let gemm = values(2 * layout.frames * 2 * d, 10, 1.0);
    let mut out = vec![0.0; layout.slots * layout.slot_elements()];
    // Window 0 to slot 2, window 1 to slot 0; slot 1 untouched; a bad slot writes nothing.
    xkv_pack(&layout, &gemm, &[2, 0], 1, &mut out);
    let mut want = vec![0.0; out.len()];
    layout.pack(&gemm[..layout.frames * 2 * d], 2, 1, &mut want);
    layout.pack(&gemm[layout.frames * 2 * d..], 0, 1, &mut want);
    assert_eq!(out, want);
    let v1 = layout.head_block(2, 1, Half::V, 1);
    assert_eq!(out[v1], gemm[d + layout.head_dim]);
    let mut untouched = vec![0.0; out.len()];
    xkv_pack(&layout, &gemm, &[-1, 3], 1, &mut untouched);
    assert!(untouched.iter().all(|v| *v == 0.0));
}
