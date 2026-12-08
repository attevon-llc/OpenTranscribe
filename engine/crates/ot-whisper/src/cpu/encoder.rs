//! The encoder on the CPU: log-mel features to the encoder output, and the cross K/V of every
//! decoder layer. The graph is [`HostModel::encode`](crate::reference::model::HostModel::encode)'s,
//! stage for stage.

use ot_cpu::CpuError;

use super::CpuModel;
use super::attention::{Attention, Operand};
use super::ops::{gelu, layer_norm};
use crate::reference::model::{Block, CrossKv, ModelError};
use crate::reference::ops::{add_inplace, im2col_conv1, im2col_conv2};

impl CpuModel {
    /// Encodes one window: `features` is `[num_mel_bins][2 * max_source_positions]`, mel-major;
    /// the result is `[max_source_positions][d_model]`.
    ///
    /// # Errors
    ///
    /// [`ModelError::Shape`] when `features` has the wrong length.
    pub fn encode(&self, features: &[f32]) -> Result<Vec<f32>, ModelError> {
        let m = &self.model;
        let (n_mels, frames, d) = (m.dims.num_mel_bins, m.dims.input_frames(), m.dims.d_model);
        if features.len() != n_mels * frames {
            return Err(ModelError::Shape(format!(
                "features hold {} values, a window is {n_mels} x {frames}",
                features.len()
            )));
        }
        let conv1 = im2col_conv1(features, n_mels, frames);
        let mut x = self.linear(&conv1, 3 * n_mels, &m.conv1)?;
        self.compute.map_in_place(&mut x, gelu);
        let conv2 = im2col_conv2(&x, frames, d);
        let mut x = self.linear(&conv2, 3 * d, &m.conv2)?;
        self.compute.map_in_place(&mut x, gelu);
        if m.enc_pos.len() != x.len() {
            return Err(ModelError::Shape("encoder positions".into()));
        }
        add_inplace(&mut x, &m.enc_pos);
        for block in &m.enc_blocks {
            self.encoder_block(block, &mut x)?;
        }
        Ok(layer_norm(&self.compute, &x, d, &m.enc_ln)?)
    }

    /// The cross-attention K and V of every decoder layer, from the encoder output.
    ///
    /// # Errors
    ///
    /// [`ModelError::Shape`] when `enc_out` is not `[rows][d_model]`.
    pub fn cross_kv(&self, enc_out: &[f32]) -> Result<CrossKv, ModelError> {
        let d = self.dims().d_model;
        let (mut k, mut v) = (Vec::new(), Vec::new());
        for block in &self.model.dec_blocks {
            // The fused weights are `[2d][d]`: K's rows, then V's.
            let (w, b) = (&block.xkv.0, &block.xkv.1);
            let half = |r: std::ops::Range<usize>| -> Result<Vec<f32>, CpuError> {
                let (w, b) = (
                    w.get(r.start * d..r.end * d).unwrap_or_default(),
                    b.get(r).unwrap_or_default(),
                );
                self.compute.linear(enc_out, d, w, Some(b))
            };
            k.push(half(0..d)?);
            v.push(half(d..2 * d)?);
        }
        Ok(CrossKv::from_layers(k, v))
    }

    /// `x · wᵀ + b` for a projection's `(w, b)`, rows split across the pool.
    fn linear(
        &self,
        x: &[f32],
        inputs: usize,
        (w, b): &(Vec<f32>, Vec<f32>),
    ) -> Result<Vec<f32>, CpuError> {
        self.compute.linear(x, inputs, w, Some(b))
    }

    /// Pre-norm self-attention and MLP, each with its residual.
    fn encoder_block(&self, block: &Block, x: &mut [f32]) -> Result<(), CpuError> {
        let d = self.dims().d_model;
        let rows = x.len() / d;
        let h = layer_norm(&self.compute, x, d, &block.attn_ln)?;
        let qkv = self.linear(&h, d, &block.qkv)?;
        let attended = Attention {
            q: Operand::new(&qkv, rows, 3 * d),
            k: Operand::new(qkv.get(d..).unwrap_or_default(), rows, 3 * d),
            v: Operand::new(qkv.get(2 * d..).unwrap_or_default(), rows, 3 * d),
            d,
            heads: self.dims().encoder_attention_heads,
        }
        .run(false, Some(&self.compute))?;
        add_inplace(x, &self.linear(&attended.out, d, &block.out)?);
        self.mlp(block, x, self.dims().encoder_ffn_dim)
    }

    /// `x += fc2(gelu(fc1(layer_norm(x))))` on an encoder layer's weights.
    fn mlp(&self, block: &Block, x: &mut [f32], ffn: usize) -> Result<(), CpuError> {
        let d = self.dims().d_model;
        self.mlp_through(
            &block.mlp_ln,
            x,
            |h| self.linear(h, d, &block.fc1),
            |f| self.linear(f, ffn, &block.fc2),
        )
    }

    /// `x += fc2(gelu(fc1(layer_norm(x))))` with the two products given: the encoder's on its
    /// weights, the decoder step's on its packed ones.
    pub(super) fn mlp_through(
        &self,
        ln: &(Vec<f32>, Vec<f32>),
        x: &mut [f32],
        fc1: impl Fn(&[f32]) -> Result<Vec<f32>, CpuError>,
        fc2: impl Fn(&[f32]) -> Result<Vec<f32>, CpuError>,
    ) -> Result<(), CpuError> {
        let h = layer_norm(&self.compute, x, self.dims().d_model, ln)?;
        let mut f = fc1(&h)?;
        self.compute.map_in_place(&mut f, gelu);
        add_inplace(x, &fc2(&f)?);
        Ok(())
    }
}
