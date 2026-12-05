//! The encoder for a group of windows, and each decoder layer's cross k/v
//!
//! mimizuku's `Engine::encode` (`src/model.rs` at 0a0aced) on cudakit: conv1 and conv2 as
//! im2col + GEMM with exact GELU, sinusoidal positions, pre-norm blocks with the flash
//! attention kernel (`enc_flash`, head dim 64, `mma.sync` + `cp.async`), residual adds fused
//! with the next layer norm, the final norm. Then, per decoder layer, one GEMM gives the
//! window's cross k and v (bias fused) and `xkv_relayout` lays them out head-contiguously so
//! a decode step reads them sequentially.

use super::Device;
use super::kernels::{Arg, int, long};
use super::mem::{Arena, Buf, cuda};
use super::weights::Weights;
use crate::config::{ENCODER_POSITIONS, HEAD_DIM, MEL_FRAMES, ModelDims};
use crate::error::{Error, Result};

/// Scratch for `group` windows per pass
pub struct Encoder {
    x1: Buf<u16>,
    h1: Buf<u16>,
    x2: Buf<u16>,
    ex: Buf<u16>,
    /// The encoder output of the last pass, `[group, 1500, d]`
    pub eh: Buf<u16>,
    eqkv: Buf<u16>,
    eatt: Buf<u16>,
    ef: Buf<u16>,
    xs: Buf<u16>,
    group: usize,
    dims: ModelDims,
}

impl Encoder {
    /// Device bytes for `group` windows
    pub fn bytes(d: &ModelDims, group: usize) -> usize {
        let (dm, ff, nm) = (d.d_model, d.ffn, d.n_mels);
        let halves = MEL_FRAMES * (3 * nm + dm)
            + ENCODER_POSITIONS * (3 * dm + dm + dm + 3 * dm + dm + ff + 2 * dm);
        2 * group * halves + 16 * super::mem::ALIGN
    }

    /// Allocates the scratch
    ///
    /// # Errors
    ///
    /// When the arena is too small
    pub fn new(arena: &mut Arena, d: &ModelDims, group: usize) -> Result<Self> {
        let (dm, ff, nm) = (d.d_model, d.ffn, d.n_mels);
        let (r1, r2) = (group * MEL_FRAMES, group * ENCODER_POSITIONS);
        Ok(Self {
            x1: arena.take(r1 * 3 * nm)?,
            h1: arena.take(r1 * dm)?,
            x2: arena.take(r2 * 3 * dm)?,
            ex: arena.take(r2 * dm)?,
            eh: arena.take(r2 * dm)?,
            eqkv: arena.take(r2 * 3 * dm)?,
            eatt: arena.take(r2 * dm)?,
            ef: arena.take(r2 * ff)?,
            xs: arena.take(r2 * 2 * dm)?,
            group,
            dims: *d,
        })
    }

    /// Encodes `n` windows of features (`mel`: `[n, n_mels, 3000]` FP16) into [`Self::eh`]
    ///
    /// # Errors
    ///
    /// For more windows than the group, or a failed launch
    pub fn encode(&self, dev: &Device, w: &Weights, mel: Buf<u16>, n: usize) -> Result<()> {
        if n == 0 || n > self.group {
            return Err(Error::invalid(format!(
                "encoder group takes 1..={} windows",
                self.group
            )));
        }
        let (d, nm, nh) = (self.dims.d_model, self.dims.n_mels, self.dims.heads);
        let (r1, r2) = (n * MEL_FRAMES, n * ENCODER_POSITIONS);
        dev.k.launch1(
            "im2col1",
            r1 * 3 * nm,
            &[
                Arg::P(mel.ptr()),
                Arg::P(self.x1.ptr()),
                long(r1 * 3 * nm),
                int(nm)?,
            ],
        )?;
        dev.linear(self.x1, 3 * nm, &w.conv1, self.h1, d, r1)?;
        dev.gelu(self.h1, r1 * d)?;
        dev.k.launch1(
            "im2col2",
            r2 * 3 * d,
            &[
                Arg::P(self.h1.ptr()),
                Arg::P(self.x2.ptr()),
                long(r2 * 3 * d),
                int(d)?,
            ],
        )?;
        dev.linear(self.x2, 3 * d, &w.conv2, self.ex, d, r2)?;
        dev.gelu(self.ex, r2 * d)?;
        dev.k.launch1(
            "add_pos",
            r2 * d,
            &[
                Arg::P(self.ex.ptr()),
                Arg::P(w.enc_pos.ptr()),
                long(r2),
                int(d)?,
                int(ENCODER_POSITIONS)?,
            ],
        )?;
        let first = w
            .enc
            .first()
            .ok_or_else(|| Error::invalid("model has no encoder layer"))?;
        dev.layernorm(self.ex, &first.ln1, self.eh, r2, d)?;
        let grid = (
            u32::try_from(ENCODER_POSITIONS.div_ceil(64)).map_err(cuda)?,
            u32::try_from(nh).map_err(cuda)?,
            u32::try_from(n).map_err(cuda)?,
        );
        for (i, l) in w.enc.iter().enumerate() {
            dev.linear(self.eh, d, &l.qkv, self.eqkv, 3 * d, r2)?;
            dev.k.launch(
                "enc_flash",
                grid,
                128,
                0,
                &[Arg::P(self.eqkv.ptr()), Arg::P(self.eatt.ptr()), int(d)?],
            )?;
            dev.linear(self.eatt, d, &l.o, self.eh, d, r2)?;
            dev.add_layernorm(self.ex, self.eh, &l.ln2, self.eh, r2, d)?;
            dev.linear(self.eh, d, &l.fc1, self.ef, self.dims.ffn, r2)?;
            dev.gelu(self.ef, r2 * self.dims.ffn)?;
            dev.linear(self.ef, self.dims.ffn, &l.fc2, self.eh, d, r2)?;
            // the last block's residual feeds the final layer norm
            let next = w.enc.get(i + 1).map_or(&w.enc_ln, |n| &n.ln1);
            dev.add_layernorm(self.ex, self.eh, next, self.eh, r2, d)?;
        }
        Ok(())
    }

    /// Cross k/v of every decoder layer for the `n` windows just encoded, into rows
    /// `slot0..slot0 + n` of `kv` (`[rows][layers][k|v][heads][1500][64]`)
    ///
    /// # Errors
    ///
    /// When a view does not fit or a launch fails
    pub fn cross_kv(
        &self,
        dev: &Device,
        w: &Weights,
        kv: Buf<u16>,
        slot0: usize,
        n: usize,
    ) -> Result<()> {
        let (d, nl) = (self.dims.d_model, self.dims.decoder_layers);
        let r2 = n * ENCODER_POSITIONS;
        let per_row = nl * 2 * d * ENCODER_POSITIONS;
        if (slot0 + n) * per_row > kv.len() {
            return Err(Error::invalid(
                "cross k/v rows outside the decoder's buffer",
            ));
        }
        debug_assert_eq!(d % HEAD_DIM, 0);
        for layer in 0..nl {
            let wl = w.xkv.w.sub(layer * 2 * d * d, 2 * d * d)?;
            let bl = w.xkv.b.sub(layer * 2 * d, 2 * d)?;
            dev.gemm(self.eh, d, wl, Some(bl), self.xs, 2 * d, r2, 2 * d, d)?;
            dev.k.launch1(
                "xkv_relayout",
                r2 * 2 * d,
                &[
                    Arg::P(self.xs.ptr()),
                    Arg::P(kv.ptr()),
                    long(r2 * 2 * d),
                    int(layer)?,
                    int(nl)?,
                    int(d)?,
                    int(slot0)?,
                ],
            )?;
        }
        Ok(())
    }
}
