//! The decoder's products on weights packed once at load (`ot_cpu::PackedWeight`).
//!
//! A decoder step multiplies a few rows (one per beam) by every projection of every layer and by
//! the token embedding (the logits), so its cost is reading those weights; packing them once
//! instead of on every call is 1.3 to 4 times faster per step (`ot-cpu`'s `linear_bench`), and
//! gives the same bits as the unpacked product on x86-64 FMA (`ot_cpu`'s packed module), so the
//! step's output is unchanged.
//!
//! Memory: a layer's projections are moved out of the [`HostModel`] into their packed form, so
//! they are held once. The token embedding is also read row by row (the step's input), so it is
//! held twice: `vocab × d_model` floats more (265 MB for turbo and large-v3). The cross-attention
//! K/V projection runs once per window over 1500 rows, where packing gains nothing, and stays in
//! the model.

use ot_cpu::{Compute, CpuError, PackedWeight};

use crate::reference::model::HostModel;

/// A projection: its packed weight and its bias.
#[derive(Debug)]
pub(super) struct Linear {
    w: PackedWeight,
    b: Vec<f32>,
}

impl Linear {
    /// Packs `pair`'s weight (`[outputs][inputs]`) and moves both out of it.
    fn take(
        compute: &Compute,
        pair: &mut (Vec<f32>, Vec<f32>),
        inputs: usize,
    ) -> Result<Self, CpuError> {
        let w = compute.pack(&pair.0, inputs)?;
        pair.0 = Vec::new();
        Ok(Self {
            w,
            b: std::mem::take(&mut pair.1),
        })
    }

    /// `x · wᵀ + b` on `compute`'s pool.
    pub(super) fn apply(&self, compute: &Compute, x: &[f32]) -> Result<Vec<f32>, CpuError> {
        compute.linear_packed(x, &self.w, Some(&self.b))
    }
}

/// One decoder layer's step projections.
#[derive(Debug)]
pub(super) struct Layer {
    pub(super) qkv: Linear,
    pub(super) out: Linear,
    pub(super) xq: Linear,
    pub(super) xout: Linear,
    pub(super) fc1: Linear,
    pub(super) fc2: Linear,
}

/// The packed decoder: every layer's step projections and the logits' weight.
#[derive(Debug)]
pub(super) struct Decoder {
    pub(super) layers: Vec<Layer>,
    pub(super) logits: PackedWeight,
}

impl Decoder {
    /// Packs the decoder of `model` on `compute`'s kernel, moving each layer's step projections
    /// out of `model`.
    ///
    /// # Errors
    ///
    /// [`CpuError::Shape`] when a weight is not whole rows of its layer's input width.
    pub(super) fn take(model: &mut HostModel, compute: &Compute) -> Result<Self, CpuError> {
        let (d, ffn) = (model.dims.d_model, model.dims.decoder_ffn_dim);
        let layers = model
            .dec_blocks
            .iter_mut()
            .map(|block| {
                Ok(Layer {
                    qkv: Linear::take(compute, &mut block.qkv, d)?,
                    out: Linear::take(compute, &mut block.out, d)?,
                    xq: Linear::take(compute, &mut block.xq, d)?,
                    xout: Linear::take(compute, &mut block.xout, d)?,
                    fc1: Linear::take(compute, &mut block.fc1, d)?,
                    fc2: Linear::take(compute, &mut block.fc2, ffn)?,
                })
            })
            .collect::<Result<_, CpuError>>()?;
        Ok(Self {
            layers,
            logits: compute.pack(&model.embed, d)?,
        })
    }
}
