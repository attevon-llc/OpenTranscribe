//! The arithmetic of a host forward pass: the exact oracle or the CPU backend's kernels.
//!
//! The host models ([`crate::reference`]) are one forward pass written once. Their heavy
//! operations (linear layers, attention, layer norm, GELU) go through a `Math`, which is either
//!
//! - `Math::Exact`: `ot_whisper::reference::ops`, `f64` accumulation in clear loops, the
//!   oracle the device path and the CPU backend are judged against; or
//! - `Math::Cpu`: the CPU backend ([`crate::cpu`]), `f32` products on `ot-cpu`'s GEMM and its
//!   thread pool, everything else the same functions run across the pool's threads.
//!
//! Every operation takes whole batches (all rows of all sequences), which changes nothing for
//! the oracle (a row's value never depends on its neighbours) and lets the backend multiply one
//! large matrix instead of many small ones.

use ot_nn::reference::conv::{GroupedConv, grouped_f32};

use crate::cpu::Cpu;
use crate::error::EncoderError;
use crate::reference::ops::{
    add_inplace, add_layer_norm, gelu_erf, layer_norm_eps, linear, self_attention,
};

/// Which arithmetic a host model runs on.
#[derive(Debug, Clone, Default)]
pub(crate) enum Math {
    /// The `f64`-accumulating reference (the oracle).
    #[default]
    Exact,
    /// The CPU backend.
    Cpu(Cpu),
}

impl Math {
    /// `x · wᵀ + b` for `x: [rows][inputs]`, `w: [outputs][inputs]`.
    pub(crate) fn linear(
        &self,
        x: &[f32],
        inputs: usize,
        w: &[f32],
        b: Option<&[f32]>,
    ) -> Result<Vec<f32>, EncoderError> {
        match self {
            Self::Exact => Ok(linear(x, inputs, w, b)),
            Self::Cpu(cpu) => Ok(cpu.compute().linear(x, inputs, w, b)?),
        }
    }

    /// `nn.LayerNorm` over rows of `d` with epsilon `eps`.
    pub(crate) fn layer_norm(
        &self,
        x: &[f32],
        d: usize,
        (w, b): (&[f32], &[f32]),
        eps: f64,
    ) -> Result<Vec<f32>, EncoderError> {
        match self {
            Self::Exact => Ok(layer_norm_eps(x, d, w, b, eps)),
            Self::Cpu(cpu) => Ok(cpu.compute().map_rows(x, d, |i, o| {
                o.copy_from_slice(&layer_norm_eps(i, d, w, b, eps));
                Ok(())
            })?),
        }
    }

    /// `LN(x + residual)` in place: the post-LN residual form of every encoder block.
    pub(crate) fn add_layer_norm(
        &self,
        x: &mut Vec<f32>,
        residual: &[f32],
        ln: (&[f32], &[f32]),
        (d, eps): (usize, f64),
    ) -> Result<(), EncoderError> {
        match self {
            Self::Exact => add_layer_norm(x, residual, d, ln, eps),
            Self::Cpu(_) => {
                add_inplace(x, residual);
                *x = self.layer_norm(x, d, ln, eps)?;
            }
        }
        Ok(())
    }

    /// Exact GELU over every element.
    pub(crate) fn gelu(&self, x: &mut [f32]) {
        match self {
            Self::Exact => x.iter_mut().for_each(|v| *v = gelu_erf(*v)),
            Self::Cpu(cpu) => cpu.compute().map_in_place(x, gelu_erf),
        }
    }

    /// Masked self-attention of every row of a batch from its fused projection
    /// `qkv: [rows][seq][3d]`, row `r` keeping the first `lens[r]` keys; `[rows][seq][d]`.
    pub(crate) fn attention(
        &self,
        qkv: &[f32],
        seq: usize,
        lens: &[usize],
        (d, heads): (usize, usize),
    ) -> Result<Vec<f32>, EncoderError> {
        match self {
            Self::Exact => {
                let row = seq * 3 * d;
                let mut out = Vec::with_capacity(lens.len() * seq * d);
                for (r, &len) in lens.iter().enumerate() {
                    out.extend(self_attention(
                        &qkv[r * row..(r + 1) * row],
                        seq,
                        len,
                        d,
                        heads,
                    ));
                }
                Ok(out)
            }
            Self::Cpu(cpu) => cpu.attention(qkv, seq, lens, (d, heads)),
        }
    }

    /// wav2vec2's grouped positional convolution with its bias, `[frames_out][channels]` (the
    /// weight tap-major, `w[o][j * c_in + c]`).
    pub(crate) fn grouped_conv(
        &self,
        x: &[f32],
        (w, b): (&[f32], &[f32]),
        shape: GroupedConv,
    ) -> Result<Vec<f32>, EncoderError> {
        match self {
            Self::Exact => Ok(grouped_f32(x, w, b, shape)),
            Self::Cpu(cpu) => cpu.grouped_conv(x, (w, b), shape),
        }
    }

    /// `f(0)..f(rows)`, concatenated: a per-row operation with no batched form (the relative
    /// attentions), spread over the pool on the CPU backend.
    pub(crate) fn per_row<F>(&self, rows: usize, f: F) -> Result<Vec<f32>, EncoderError>
    where
        F: Fn(usize) -> Vec<f32> + Sync,
    {
        match self {
            Self::Exact => Ok((0..rows).flat_map(f).collect()),
            Self::Cpu(cpu) => Ok(cpu
                .compute()
                .collect(rows, |r| Ok(f(r)))?
                .into_iter()
                .flatten()
                .collect()),
        }
    }
}
