//! Relative attention in the FP32 host reference: MPNet's bucketed bias.
//!
//! The attention itself is `ot_nn`'s host reference of the kernel
//! ([`ot_nn::reference::relbias::attention`]), checked there against `transformers` layer by
//! layer; here it is called per row, as the reference runs every block.

use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::relbias;

use crate::config::{Dims, Relative};
use crate::layout;
use crate::weights::{TensorSource, WeightsError};

/// A model's relative attention with its weights, for the host reference.
#[derive(Debug, Clone)]
pub enum HostRelative {
    /// MPNet: the `[heads][32]` bias table.
    Buckets {
        /// `rel.bias`.
        table: Vec<f32>,
    },
}

impl HostRelative {
    /// The relative attention of `src`'s model, if it has one.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub fn new(src: &dyn TensorSource) -> Result<Option<Self>, WeightsError> {
        Ok(match src.manifest().relative {
            None => None,
            Some(Relative::Buckets { .. }) => Some(Self::Buckets {
                table: src.tensor_f32(layout::REL_BIAS)?,
            }),
        })
    }

    /// The attention of one row's fused projection `qkv` (`[seq][3d]`, `len` valid keys),
    /// `[seq][d]`.
    #[must_use]
    pub fn attend(&self, qkv: &[f32], (seq, len): (usize, usize), dims: &Dims) -> Vec<f32> {
        let (d, head_dim) = (dims.hidden_size, dims.head_dim());
        let lens = [u32::try_from(len.min(seq)).unwrap_or(u32::MAX)];
        match self {
            Self::Buckets { table } => relbias::attention(
                qkv,
                &lens,
                table,
                LenAttention {
                    batch: 1,
                    seq,
                    d,
                    head_dim,
                    scale: LenAttention::default_scale(head_dim),
                },
            ),
        }
    }
}
