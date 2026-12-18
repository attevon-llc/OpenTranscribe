//! Host reference of the encoder glue kernels (`wenc_*`), at the kernels' FP16 rounding points.
//!
//! The arithmetic is [`super::ops`]' (the operation references, checked stage by stage
//! against `transformers` FP32 in `tests/host_model.rs`); this file adds only what the device
//! does on top: batches of windows, FP16 storage rounded to nearest even where the kernel stores
//! (mimizuku's `rh`), the in-place fused residual and layer norm, the bias fill and the
//! batched cross K/V pack with a slot table. Values are FP32 holding FP16 values. Layouts are the
//! device's (`crate::layout`): log-mel `[batch][n_mels][frames]`, activations
//! `[batch · positions][width]`, im2col tap-major.

use half::f16;

use super::ops;
use crate::xkv::XkvLayout;

/// `value` rounded to the nearest FP16 (ties to even), as the kernels store it.
#[must_use]
pub fn round_f16(value: f32) -> f32 {
    f16::from_f32(value).to_f32()
}

/// `wenc_im2col1` over a batch: each window's [`ops::im2col_conv1`], concatenated.
#[must_use]
pub(crate) fn im2col1(mel: &[f32], n_mels: usize, frames: usize) -> Vec<f32> {
    mel.chunks_exact(n_mels * frames)
        .flat_map(|window| ops::im2col_conv1(window, n_mels, frames))
        .collect()
}

/// `wenc_im2col2` over a batch: each window's [`ops::im2col_conv2`], concatenated.
#[must_use]
pub(crate) fn im2col2(h1: &[f32], frames: usize, d: usize) -> Vec<f32> {
    h1.chunks_exact(frames * d)
        .flat_map(|window| ops::im2col_conv2(window, frames, d))
        .collect()
}

/// `wenc_add_pos`: `x[r] = round(x[r] + pos[r mod period])` over rows of `d`.
pub(crate) fn add_pos(x: &mut [f32], pos: &[f32], d: usize, period: usize) {
    for (r, row) in x.chunks_exact_mut(d).enumerate() {
        let table = &pos[(r % period) * d..][..d];
        for (value, p) in row.iter_mut().zip(table) {
            *value = round_f16(*value + p);
        }
    }
}

/// `wenc_layernorm`: `ops::layer_norm` rounded once to FP16.
#[must_use]
pub fn layernorm(x: &[f32], d: usize, w: &[f32], b: &[f32]) -> Vec<f32> {
    ops::layer_norm(x, d, w, b)
        .into_iter()
        .map(round_f16)
        .collect()
}

/// `wenc_add_layernorm`, in place: `x = round(x + dx)`, then `dx = round(layer_norm(x))`.
pub fn add_layernorm(x: &mut [f32], dx: &mut [f32], d: usize, norm: (&[f32], &[f32])) {
    for (value, delta) in x.iter_mut().zip(dx.iter()) {
        *value = round_f16(*value + delta);
    }
    dx.copy_from_slice(&layernorm(x, d, norm.0, norm.1));
}

/// `wenc_fill_bias`: `y` (`[rows][ld]`) with the first `bias.len()` columns of every row set to
/// `bias` and the rest as they were.
pub(crate) fn fill_bias(y: &mut [f32], ld: usize, bias: &[f32]) {
    for row in y.chunks_exact_mut(ld) {
        row[..bias.len()].copy_from_slice(bias);
    }
}

/// `wenc_xkv_pack`: window `g` of `gemm` (`[windows · frames][2d]`) packed by
/// [`XkvLayout::pack`] into slot `slots[g]` of `out`. A slot outside `out` writes nothing, as on
/// the device.
pub(crate) fn xkv_pack(
    layout: &XkvLayout,
    gemm: &[f32],
    slots: &[i32],
    layer: usize,
    out: &mut [f32],
) {
    let window = layout.frames * 2 * layout.heads * layout.head_dim;
    for (rows, slot) in gemm.chunks_exact(window).zip(slots) {
        if let Ok(slot) = usize::try_from(*slot)
            && slot < layout.slots
        {
            layout.pack(rows, slot, layer, out);
        }
    }
}

#[cfg(test)]
#[path = "enc_tests.rs"]
mod tests;
