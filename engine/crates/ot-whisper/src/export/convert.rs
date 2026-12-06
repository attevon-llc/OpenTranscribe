//! Checkpoint tensors to the exported layout ([`crate::layout`]), in `f32`.

use super::ExportError;
use super::snapshot::HfWeights;
use crate::layout::{self, part};
use crate::manifest::Dims;

/// A converted tensor: name, shape, values.
pub(super) type Converted = (String, Vec<usize>, Vec<f32>);

/// Every tensor of [`layout::tensor_shapes`], read from `weights` and rearranged.
pub(super) fn convert(dims: &Dims, weights: &HfWeights) -> Result<Vec<Converted>, ExportError> {
    let read = Reader { dims, weights };
    let mut out = Vec::new();
    for (name, shape) in layout::tensor_shapes(dims) {
        let values = read.tensor(&name, &shape)?;
        out.push((name, shape, values));
    }
    Ok(out)
}

struct Reader<'a> {
    dims: &'a Dims,
    weights: &'a HfWeights,
}

impl Reader<'_> {
    fn tensor(&self, name: &str, shape: &[usize]) -> Result<Vec<f32>, ExportError> {
        let d = self.dims.d_model;
        let values = match name {
            layout::CONV1_W => {
                let w = self.get("encoder.conv1.weight", &[d, self.dims.num_mel_bins, 3])?;
                layout::conv_tap_major(&w, d, self.dims.num_mel_bins, 3)
            }
            layout::CONV2_W => {
                let w = self.get("encoder.conv2.weight", &[d, d, 3])?;
                layout::conv_tap_major(&w, d, d, 3)
            }
            layout::CONV1_B => self.get("encoder.conv1.bias", shape)?,
            layout::CONV2_B => self.get("encoder.conv2.bias", shape)?,
            layout::ENC_POS => self.get("encoder.embed_positions.weight", shape)?,
            layout::ENC_LN_W => self.get("encoder.layer_norm.weight", shape)?,
            layout::ENC_LN_B => self.get("encoder.layer_norm.bias", shape)?,
            layout::DEC_EMBED => self.get("decoder.embed_tokens.weight", shape)?,
            layout::DEC_POS => self.get("decoder.embed_positions.weight", shape)?,
            layout::DEC_LN_W => self.get("decoder.layer_norm.weight", shape)?,
            layout::DEC_LN_B => self.get("decoder.layer_norm.bias", shape)?,
            _ => return self.layer_tensor(name, shape),
        };
        Ok(values)
    }

    /// `enc.<i>.<part>` or `dec.<i>.<part>`.
    fn layer_tensor(&self, name: &str, shape: &[usize]) -> Result<Vec<f32>, ExportError> {
        let unknown = || ExportError::Invalid(format!("no conversion for `{name}`"));
        let mut it = name.splitn(3, '.');
        let (side, layer, p) = match (it.next(), it.next(), it.next()) {
            (Some(side), Some(layer), Some(p)) => (side, layer, p),
            _ => return Err(unknown()),
        };
        let prefix = match side {
            "enc" => format!("encoder.layers.{layer}"),
            "dec" => format!("decoder.layers.{layer}"),
            _ => return Err(unknown()),
        };
        let d = self.dims.d_model;
        let at = |rest: &str| format!("{prefix}.{rest}");
        let values = match p {
            part::ATTN_LN_W => self.get(&at("self_attn_layer_norm.weight"), shape)?,
            part::ATTN_LN_B => self.get(&at("self_attn_layer_norm.bias"), shape)?,
            part::QKV_W => self.stack(&at("self_attn"), &["q", "k", "v"], &[d, d])?,
            part::QKV_B => self.stack_bias(&at("self_attn"), &["q", "k", "v"])?,
            part::OUT_W => self.get(&at("self_attn.out_proj.weight"), shape)?,
            part::OUT_B => self.get(&at("self_attn.out_proj.bias"), shape)?,
            part::XATTN_LN_W => self.get(&at("encoder_attn_layer_norm.weight"), shape)?,
            part::XATTN_LN_B => self.get(&at("encoder_attn_layer_norm.bias"), shape)?,
            part::XQ_W => self.get(&at("encoder_attn.q_proj.weight"), shape)?,
            part::XQ_B => self.get(&at("encoder_attn.q_proj.bias"), shape)?,
            part::XKV_W => self.stack(&at("encoder_attn"), &["k", "v"], &[d, d])?,
            part::XKV_B => self.stack_bias(&at("encoder_attn"), &["k", "v"])?,
            part::XOUT_W => self.get(&at("encoder_attn.out_proj.weight"), shape)?,
            part::XOUT_B => self.get(&at("encoder_attn.out_proj.bias"), shape)?,
            part::MLP_LN_W => self.get(&at("final_layer_norm.weight"), shape)?,
            part::MLP_LN_B => self.get(&at("final_layer_norm.bias"), shape)?,
            part::FC1_W => self.get(&at("fc1.weight"), shape)?,
            part::FC1_B => self.get(&at("fc1.bias"), shape)?,
            part::FC2_W => self.get(&at("fc2.weight"), shape)?,
            part::FC2_B => self.get(&at("fc2.bias"), shape)?,
            _ => return Err(unknown()),
        };
        Ok(values)
    }

    /// Projection weights `<attn>.<p>_proj.weight` stacked along the output dimension.
    fn stack(&self, attn: &str, parts: &[&str], shape: &[usize]) -> Result<Vec<f32>, ExportError> {
        let mut out = Vec::new();
        for p in parts {
            out.extend(self.get(&format!("{attn}.{p}_proj.weight"), shape)?);
        }
        Ok(out)
    }

    /// Projection biases stacked the same way; Whisper's `k_proj` has no bias, so its part is
    /// zero (`bias=False` in `WhisperAttention`).
    fn stack_bias(&self, attn: &str, parts: &[&str]) -> Result<Vec<f32>, ExportError> {
        let d = self.dims.d_model;
        let mut out = Vec::new();
        for p in parts {
            if *p == "k" {
                out.extend(std::iter::repeat_n(0.0, d));
            } else {
                out.extend(self.get(&format!("{attn}.{p}_proj.bias"), &[d])?);
            }
        }
        Ok(out)
    }

    fn get(&self, name: &str, shape: &[usize]) -> Result<Vec<f32>, ExportError> {
        let (found, values) = self.weights.f32(name)?;
        if found != shape {
            return Err(ExportError::Invalid(format!(
                "`{name}` has shape {found:?}, the config implies {shape:?}"
            )));
        }
        Ok(values)
    }
}
