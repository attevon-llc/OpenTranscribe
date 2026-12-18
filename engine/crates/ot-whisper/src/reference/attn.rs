//! Host reference of the fused encoder self-attention (`wattn_enc_flash_f16`).
//!
//! [`plain`] is the oracle: `super::ops::Attention` (the host model's, `softmax((q / 8) kᵀ) v` per
//! head, checked against `transformers`) on each window of the fused QKV. `tiled` computes
//! what the kernel computes, in the kernel's order (sums in f64, so only the order is the
//! kernel's): keys in tiles of [`KEY_TILE`], an online
//! softmax that rescales the running sum and output at each tile, keys past the window masked,
//! and with [`Probabilities::Fp16`] the probabilities rounded to FP16 before `P · V` and the
//! output rounded once. Its tests pin the tiling to the plain softmax, so the kernel leg can
//! judge the device against [`plain`] alone (tolerance class *fused*).

#[cfg(test)]
use super::enc::round_f16;
use super::ops::Attention;
#[cfg(test)]
use super::ops::dot;

/// Keys per tile of the kernel's online softmax.
#[cfg(test)]
pub(crate) const KEY_TILE: usize = 64;

/// Head width of every Whisper model.
pub(crate) const HEAD_DIM: usize = 64;

/// One call: `batch` windows of `frames` positions, model width `d` (heads of 64).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EncAttention {
    /// Windows.
    pub batch: usize,
    /// Positions per window (1,500).
    pub frames: usize,
    /// Model width, a multiple of 64.
    pub d: usize,
}

/// Whether `tiled` rounds the probabilities and the output to FP16, as the kernel does.
#[cfg(test)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Probabilities {
    /// FP16 probabilities into `P · V` and an FP16 output: the kernel's arithmetic.
    Fp16,
    /// FP32 throughout: the tiling alone, comparable with [`plain`].
    Fp32,
}

/// The attention of each window of `qkv` (`[batch · frames, 3d]`, Q then K then V) as
/// `[batch · frames, d]`, by `Attention`.
#[must_use]
pub fn plain(qkv: &[f32], shape: EncAttention) -> Vec<f32> {
    let d = shape.d;
    let mut out = Vec::with_capacity(shape.batch * shape.frames * d);
    for window in qkv.chunks_exact(shape.frames * 3 * d) {
        let [q, k, v] = [0, 1, 2].map(|part| {
            window
                .chunks_exact(3 * d)
                .flat_map(|row| &row[part * d..(part + 1) * d])
                .copied()
                .collect::<Vec<f32>>()
        });
        let heads = d / HEAD_DIM;
        out.extend(
            Attention {
                q: &q,
                k: &k,
                v: &v,
                d,
                heads,
            }
            .run(None),
        );
    }
    out
}

/// The kernel's tiled online softmax; see the module docs.
#[cfg(test)]
#[must_use]
pub(crate) fn tiled(qkv: &[f32], shape: EncAttention, probabilities: Probabilities) -> Vec<f32> {
    let EncAttention { batch, frames, d } = shape;
    let round = |x: f32| match probabilities {
        Probabilities::Fp16 => round_f16(x),
        Probabilities::Fp32 => x,
    };
    let row = |g: usize, t: usize| &qkv[(g * frames + t) * 3 * d..][..3 * d];
    let mut out = vec![0.0f32; batch * frames * d];
    let mut scores = [0.0f32; KEY_TILE];
    for g in 0..batch {
        for head in 0..d / HEAD_DIM {
            let cols = head * HEAD_DIM..(head + 1) * HEAD_DIM;
            for i in 0..frames {
                let q = &row(g, i)[cols.clone()];
                let (mut m, mut l) = (f32::NEG_INFINITY, 0.0f64);
                let mut o = [0.0f64; HEAD_DIM];
                for tile in (0..frames).step_by(KEY_TILE) {
                    let keys = tile..(tile + KEY_TILE).min(frames);
                    let mut tile_max = f32::NEG_INFINITY;
                    for (s, j) in scores.iter_mut().zip(keys.clone()) {
                        let k = &row(g, j)[d..2 * d][cols.clone()];
                        *s = dot(q, k) as f32 * 0.125;
                        tile_max = tile_max.max(*s);
                    }
                    let next = m.max(tile_max);
                    let correction = f64::from(m - next).exp();
                    m = next;
                    l *= correction;
                    o.iter_mut().for_each(|a| *a *= correction);
                    for (s, j) in scores.iter().zip(keys) {
                        let p = f64::from(s - m).exp();
                        l += p;
                        let v = &row(g, j)[2 * d..][cols.clone()];
                        for (a, x) in o.iter_mut().zip(v) {
                            *a += f64::from(round(p as f32)) * f64::from(*x);
                        }
                    }
                }
                let dst = &mut out[(g * frames + i) * d..][cols.clone()];
                for (y, a) in dst.iter_mut().zip(o) {
                    *y = round((a / l) as f32);
                }
            }
        }
    }
    out
}

#[cfg(test)]
#[path = "attn_tests.rs"]
mod tests;
