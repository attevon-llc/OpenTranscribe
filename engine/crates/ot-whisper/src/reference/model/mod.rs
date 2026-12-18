//! The FP32 host reference of the whole Whisper model, built from [`super::ops`] (plan
//! section 5.6, `reference/model.rs`).
//!
//! It reads the exported layout ([`crate::layout`]) through [`ModelWeights`], so it checks the
//! exporter as well as the arithmetic: if it agrees with `transformers` stage by stage on the
//! synthetic model (O-synth-T), the fused projections and the tap-major convolutions are right.
//! It is the oracle mode the device runtime is compared with on the CPU, and the
//! [`LogitSource`](super::search::LogitSource) the search reference decodes with.
//!
//! - [`encoder`]: features to the encoder output, with every stage on request.
//! - [`decoder`]: cross K/V of a window, one decoder step over a KV cache, teacher forcing, and
//!   a `HostDecoder` that serves logits for any token sequence.

pub mod decoder;
pub mod encoder;

use std::collections::BTreeMap;

use thiserror::Error;

pub(crate) use decoder::HostDecoder;
pub use decoder::{CrossKv, DecoderCache, StepOutput};

use crate::layout::{self, part};
use crate::manifest::Dims;
use crate::weights::{ModelWeights, WeightsError};

/// An input the model cannot take.
#[derive(Debug, Clone, Error, PartialEq, Eq)]
pub enum ModelError {
    /// A tensor of the wrong length.
    #[error("shape: {0}")]
    Shape(String),
    /// A token id outside the vocabulary.
    #[error("token {0} is outside the vocabulary")]
    Token(u32),
    /// More tokens than the decoder has positions.
    #[error("position {0} is past max_target_positions")]
    Position(usize),
}

/// Activations by stage name, `f32`, in the oracle's names (`conv1`, `enc_in`,
/// `enc_layer<k>_out`, `enc_out`, `dec_embed`, `dec_layer<k>_out`, `dec_out`, `logits`,
/// `dec_cross_attn<k>`), as `scripts/bench/wn_oracle/oracle_synth_transformers.py` writes them.
pub type Stages = BTreeMap<String, Vec<f32>>;

/// One transformer block's weights; the cross-attention ones are empty in the encoder.
#[derive(Debug, Clone, Default)]
pub(crate) struct Block {
    pub(crate) attn_ln: (Vec<f32>, Vec<f32>),
    pub(crate) qkv: (Vec<f32>, Vec<f32>),
    pub(crate) out: (Vec<f32>, Vec<f32>),
    pub(crate) xattn_ln: (Vec<f32>, Vec<f32>),
    pub(crate) xq: (Vec<f32>, Vec<f32>),
    pub(crate) xkv: (Vec<f32>, Vec<f32>),
    pub(crate) xout: (Vec<f32>, Vec<f32>),
    pub(crate) mlp_ln: (Vec<f32>, Vec<f32>),
    pub(crate) fc1: (Vec<f32>, Vec<f32>),
    pub(crate) fc2: (Vec<f32>, Vec<f32>),
}

/// The whole model in `f32` host memory.
#[derive(Debug, Clone)]
pub struct HostModel {
    pub(crate) dims: Dims,
    pub(crate) conv1: (Vec<f32>, Vec<f32>),
    pub(crate) conv2: (Vec<f32>, Vec<f32>),
    pub(crate) enc_pos: Vec<f32>,
    pub(crate) enc_blocks: Vec<Block>,
    pub(crate) enc_ln: (Vec<f32>, Vec<f32>),
    pub(crate) embed: Vec<f32>,
    pub(crate) dec_pos: Vec<f32>,
    pub(crate) dec_blocks: Vec<Block>,
    pub(crate) dec_ln: (Vec<f32>, Vec<f32>),
}

impl HostModel {
    /// Reads every tensor of `weights` into `f32`.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read (the loader already checked them all).
    pub fn new(weights: &ModelWeights) -> Result<Self, WeightsError> {
        let get = |name: &str| weights.f32(name);
        let pair = |w: &str, b: &str| -> Result<(Vec<f32>, Vec<f32>), WeightsError> {
            Ok((get(w)?, get(b)?))
        };
        let dims = weights.manifest().dims;
        let block = |name: &dyn Fn(&str) -> String, cross: bool| -> Result<Block, WeightsError> {
            let p = |w: &str, b: &str| pair(&name(w), &name(b));
            let mut block = Block {
                attn_ln: p(part::ATTN_LN_W, part::ATTN_LN_B)?,
                qkv: p(part::QKV_W, part::QKV_B)?,
                out: p(part::OUT_W, part::OUT_B)?,
                mlp_ln: p(part::MLP_LN_W, part::MLP_LN_B)?,
                fc1: p(part::FC1_W, part::FC1_B)?,
                fc2: p(part::FC2_W, part::FC2_B)?,
                ..Block::default()
            };
            if cross {
                block.xattn_ln = p(part::XATTN_LN_W, part::XATTN_LN_B)?;
                block.xq = p(part::XQ_W, part::XQ_B)?;
                block.xkv = p(part::XKV_W, part::XKV_B)?;
                block.xout = p(part::XOUT_W, part::XOUT_B)?;
            }
            Ok(block)
        };
        let enc_blocks = (0..dims.encoder_layers)
            .map(|l| block(&|p: &str| layout::enc(l, p), false))
            .collect::<Result<_, _>>()?;
        let dec_blocks = (0..dims.decoder_layers)
            .map(|l| block(&|p: &str| layout::dec(l, p), true))
            .collect::<Result<_, _>>()?;
        Ok(Self {
            dims,
            conv1: pair(layout::CONV1_W, layout::CONV1_B)?,
            conv2: pair(layout::CONV2_W, layout::CONV2_B)?,
            enc_pos: get(layout::ENC_POS)?,
            enc_blocks,
            enc_ln: pair(layout::ENC_LN_W, layout::ENC_LN_B)?,
            embed: get(layout::DEC_EMBED)?,
            dec_pos: get(layout::DEC_POS)?,
            dec_blocks,
            dec_ln: pair(layout::DEC_LN_W, layout::DEC_LN_B)?,
        })
    }

    /// The model's dimensions.
    #[must_use]
    pub fn dims(&self) -> &Dims {
        &self.dims
    }
}
