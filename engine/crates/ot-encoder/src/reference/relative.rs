//! Relative attention in the FP32 host reference: MPNet's bucketed bias and DeBERTa-v2's
//! disentangled attention, and the DeBERTa-v2 projections every backend derives at load.
//!
//! The attention itself is `ot_nn`'s host reference of each kernel
//! ([`ot_nn::reference::relbias::attention`], [`ot_nn::reference::deberta::attention`]), checked
//! there against `transformers` layer by layer; here it is called per row, as the reference
//! runs every block.
//!
//! **DeBERTa-v2's relative projections are constants of the model.** `DebertaV2Encoder`
//! normalises `rel_embeddings` (`get_rel_embedding`, `norm_rel_ebd = layer_norm`) and every
//! layer projects them with its own `query_proj` and `key_proj` (`share_att_key`) on every
//! forward pass; none of that depends on the input. `projections` computes them once, from
//! the exported tensors, and every backend reads the result: the reference here, the host
//! emulation and the CUDA weights (`derived`, under `layout::part::POS_Q` and
//! `layout::part::POS_K`).

use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::deberta::{self, DebertaAttention, RelPositions};
use ot_nn::reference::relbias;

use crate::config::{Dims, Relative};
use crate::layout::{self, part};
use crate::reference::ops::{layer_norm_eps, linear};
use crate::weights::{TensorSource, WeightsError};

/// The `ot_nn` position settings of a disentangled model.
#[must_use]
pub(crate) fn positions(relative: Relative) -> Option<RelPositions> {
    match relative {
        Relative::Disentangled {
            position_buckets,
            max_relative_positions,
        } => Some(RelPositions {
            position_buckets,
            max_relative_positions,
        }),
        Relative::Buckets { .. } => None,
    }
}

/// One layer's `(pos_q, pos_k)`: `query_proj(LN(rel))` and `key_proj(LN(rel))`, each
/// `[2·span, d]`.
pub(crate) type Projections = (Vec<f32>, Vec<f32>);

/// Every layer's [`Projections`] of a disentangled model; empty for any other.
///
/// # Errors
///
/// [`WeightsError`] for a tensor that cannot be read.
pub(crate) fn projections(src: &dyn TensorSource) -> Result<Vec<Projections>, WeightsError> {
    let m = src.manifest();
    if !matches!(m.relative, Some(Relative::Disentangled { .. })) {
        return Ok(Vec::new());
    }
    let d = m.dims.hidden_size;
    let normed = layer_norm_eps(
        &src.tensor_f32(layout::REL_EMB)?,
        d,
        &src.tensor_f32(layout::REL_LN_W)?,
        &src.tensor_f32(layout::REL_LN_B)?,
        m.dims.layer_norm_eps,
    );
    (0..m.dims.num_layers)
        .map(|k| {
            // The fused projection's rows are Q then K then V (`layout`).
            let w = src.tensor_f32(&layout::layer(k, part::QKV_W))?;
            let b = src.tensor_f32(&layout::layer(k, part::QKV_B))?;
            let (wq, wk) = (&w[..d * d], &w[d * d..2 * d * d]);
            let (bq, bk) = (&b[..d], &b[d..2 * d]);
            Ok((
                linear(&normed, d, wq, Some(bq)),
                linear(&normed, d, wk, Some(bk)),
            ))
        })
        .collect()
}

/// [`projections`] by their layout names, for the backends that load tensors by name.
///
/// # Errors
///
/// As [`projections`].
pub(crate) fn derived(src: &dyn TensorSource) -> Result<Vec<(String, Vec<f32>)>, WeightsError> {
    Ok(projections(src)?
        .into_iter()
        .enumerate()
        .flat_map(|(k, (q, kk))| {
            [
                (layout::layer(k, part::POS_Q), q),
                (layout::layer(k, part::POS_K), kk),
            ]
        })
        .collect())
}

/// A model's relative attention with its weights, for the host reference.
#[derive(Debug, Clone)]
pub(crate) enum HostRelative {
    /// MPNet: the `[heads][32]` bias table.
    Buckets {
        /// `rel.bias`.
        table: Vec<f32>,
    },
    /// DeBERTa-v2: the settings and each layer's projections.
    Disentangled {
        /// The relative position settings.
        positions: RelPositions,
        /// `(pos_q, pos_k)` per layer.
        layers: Vec<Projections>,
    },
}

impl HostRelative {
    /// The relative attention of `src`'s model, if it has one.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub(crate) fn new(src: &dyn TensorSource) -> Result<Option<Self>, WeightsError> {
        Ok(match src.manifest().relative {
            None => None,
            Some(Relative::Buckets { .. }) => Some(Self::Buckets {
                table: src.tensor_f32(layout::REL_BIAS)?,
            }),
            Some(r @ Relative::Disentangled { .. }) => Some(Self::Disentangled {
                positions: positions(r).ok_or_else(|| {
                    WeightsError::Mismatch("disentangled without positions".into())
                })?,
                layers: projections(src)?,
            }),
        })
    }

    /// The attention of one row's fused projection `qkv` (`[seq][3d]`, `len` valid keys) in
    /// layer `layer`, `[seq][d]`.
    #[must_use]
    pub(crate) fn attend(
        &self,
        layer: usize,
        qkv: &[f32],
        (seq, len): (usize, usize),
        dims: &Dims,
    ) -> Vec<f32> {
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
            Self::Disentangled { positions, layers } => match layers.get(layer) {
                Some((pos_q, pos_k)) => deberta::attention(
                    qkv,
                    (pos_q, pos_k),
                    &lens,
                    DebertaAttention {
                        batch: 1,
                        seq,
                        d,
                        head_dim,
                        positions: *positions,
                    },
                ),
                // `projections` makes one entry per layer; a missing one is a NaN row, never a
                // silent zero.
                None => vec![f32::NAN; seq * d],
            },
        }
    }
}
