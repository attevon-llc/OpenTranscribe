//! The encoder of the host reference: log-mel features to the encoder output.

use super::{Block, HostModel, ModelError, Stages};
use crate::reference::ops::{
    Attention, add_inplace, gelu_erf, im2col_conv1, im2col_conv2, layer_norm, linear,
};

impl HostModel {
    /// Encodes one window: `features` is `[num_mel_bins][2 * max_source_positions]`, mel-major,
    /// as the front end writes it; the result is `[max_source_positions][d_model]`. With
    /// `stages`, every intermediate is recorded under the oracle's names.
    ///
    /// # Errors
    ///
    /// [`ModelError::Shape`] when `features` has the wrong length.
    pub fn encode(
        &self,
        features: &[f32],
        mut stages: Option<&mut Stages>,
    ) -> Result<Vec<f32>, ModelError> {
        let dims = &self.dims;
        let (n_mels, frames, d) = (dims.num_mel_bins, dims.input_frames(), dims.d_model);
        if features.len() != n_mels * frames {
            return Err(ModelError::Shape(format!(
                "features hold {} values, a window is {n_mels} x {frames}",
                features.len()
            )));
        }
        let mut record = |name: &str, x: &[f32]| {
            if let Some(s) = stages.as_deref_mut() {
                s.insert(name.to_string(), x.to_vec());
            }
        };
        let mut x = linear(
            &im2col_conv1(features, n_mels, frames),
            3 * n_mels,
            &self.conv1.0,
            Some(&self.conv1.1),
        );
        x.iter_mut().for_each(|v| *v = gelu_erf(*v));
        record("conv1", &x);
        let mut x = linear(
            &im2col_conv2(&x, frames, d),
            3 * d,
            &self.conv2.0,
            Some(&self.conv2.1),
        );
        x.iter_mut().for_each(|v| *v = gelu_erf(*v));
        record("conv2", &x);
        add_inplace(&mut x, &self.enc_pos);
        record("enc_in", &x);
        for (k, block) in self.enc_blocks.iter().enumerate() {
            self.encoder_block(block, &mut x);
            record(&format!("enc_layer{k}_out"), &x);
        }
        let out = layer_norm(&x, d, &self.enc_ln.0, &self.enc_ln.1);
        record("enc_out", &out);
        Ok(out)
    }

    /// Pre-norm self-attention and MLP, each with its residual (`WhisperEncoderLayer`).
    fn encoder_block(&self, block: &Block, x: &mut [f32]) {
        let d = self.dims.d_model;
        let h = layer_norm(x, d, &block.attn_ln.0, &block.attn_ln.1);
        let qkv = linear(&h, d, &block.qkv.0, Some(&block.qkv.1));
        let [q, k, v] = split_columns::<3>(&qkv, d);
        let attended = Attention {
            q: &q,
            k: &k,
            v: &v,
            d,
            heads: self.dims.encoder_attention_heads,
        }
        .run(None);
        add_inplace(x, &linear(&attended, d, &block.out.0, Some(&block.out.1)));
        self.mlp(block, x, self.dims.encoder_ffn_dim);
    }

    /// `x += fc2(gelu(fc1(layer_norm(x))))`.
    pub(super) fn mlp(&self, block: &Block, x: &mut [f32], ffn: usize) {
        let d = self.dims.d_model;
        let h = layer_norm(x, d, &block.mlp_ln.0, &block.mlp_ln.1);
        let mut f = linear(&h, d, &block.fc1.0, Some(&block.fc1.1));
        f.iter_mut().for_each(|v| *v = gelu_erf(*v));
        add_inplace(x, &linear(&f, ffn, &block.fc2.0, Some(&block.fc2.1)));
    }
}

/// Splits `[rows][N * d]` into `N` matrices `[rows][d]` (a fused projection's outputs).
pub(super) fn split_columns<const N: usize>(x: &[f32], d: usize) -> [Vec<f32>; N] {
    let rows = x.len() / (N * d).max(1);
    std::array::from_fn(|part| {
        let mut out = Vec::with_capacity(rows * d);
        for row in x.chunks_exact(N * d) {
            out.extend_from_slice(&row[part * d..(part + 1) * d]);
        }
        out
    })
}
