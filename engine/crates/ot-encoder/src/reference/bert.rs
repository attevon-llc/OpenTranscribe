//! The FP32 host reference of the token families: BERT, RoBERTa/XLM-R, DistilBERT, MPNet and
//! DeBERTa-v2.
//!
//! One block for all of them (`BertLayer`, `XLMRobertaLayer`, DistilBERT's `TransformerBlock`,
//! `MPNetLayer` and `DebertaV2Layer` compute the same thing around their attention): fused QKV,
//! masked self-attention, output projection, `LN(x + ·)`, GELU MLP, `LN(x + ·)`. The families
//! differ in the embedding layer (`crate::config::position_ids`, token types or none, a
//! position table or none, DeBERTa's zeroed padding), in the attention (plain, MPNet's bucketed
//! bias or DeBERTa's disentangled terms, [`super::relative`]) and in the head, which
//! [`crate::heads`] computes. It reads the exported layout through [`TensorSource`], so it checks
//! the exporter as well as the arithmetic.

use crate::backend::{EncoderBackend, Output};
use crate::batch::TokenBatch;
use crate::config::{Dims, Family, position_ids};
use crate::error::EncoderError;
use crate::heads::{self, HeadWeights};
use crate::layout::{self, part};
use crate::manifest::Manifest;
use crate::math::Math;
use crate::reference::Stages;
use crate::reference::relative::HostRelative;
use crate::weights::{TensorSource, WeightsError};

/// A weight matrix and its bias.
pub(crate) type Linear = (Vec<f32>, Vec<f32>);

/// One post-LN block's weights (BERT's and wav2vec2's layers are the same block).
#[derive(Debug, Clone)]
pub(crate) struct Layer {
    qkv: Linear,
    out: Linear,
    attn_ln: Linear,
    fc1: Linear,
    fc2: Linear,
    mlp_ln: Linear,
}

impl Layer {
    /// Layer `i`'s tensors from `src`.
    pub(crate) fn read(src: &dyn TensorSource, i: usize) -> Result<Self, WeightsError> {
        let p = |w: &str, b: &str| -> Result<Linear, WeightsError> {
            Ok((
                src.tensor_f32(&layout::layer(i, w))?,
                src.tensor_f32(&layout::layer(i, b))?,
            ))
        };
        Ok(Self {
            qkv: p(part::QKV_W, part::QKV_B)?,
            out: p(part::OUT_W, part::OUT_B)?,
            attn_ln: p(part::ATTN_LN_W, part::ATTN_LN_B)?,
            fc1: p(part::FC1_W, part::FC1_B)?,
            fc2: p(part::FC2_W, part::FC2_B)?,
            mlp_ln: p(part::MLP_LN_W, part::MLP_LN_B)?,
        })
    }
}

/// The shape of a batch a block runs over: `seq` positions per row and the valid keys of each.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Rows<'a> {
    pub(crate) seq: usize,
    pub(crate) lens: &'a [usize],
}

/// One post-LN block over a whole batch `[rows * seq][d]`, in place: fused QKV, masked
/// self-attention, output projection, `LN(x + ·)`, GELU MLP, `LN(x + ·)` (`BertLayer`,
/// `Wav2Vec2EncoderLayer`).
pub(crate) fn post_ln_block(
    math: &Math,
    layer: &Layer,
    x: &mut [f32],
    rows: Rows<'_>,
    dims: &Dims,
) -> Result<(), EncoderError> {
    let (d, heads) = (dims.hidden_size, dims.num_heads);
    post_ln_block_with(math, layer, x, dims, &|qkv| {
        math.attention(qkv, rows.seq, rows.lens, (d, heads))
    })
}

/// A block's attention: the fused projection in, the attended values out.
type Attend<'a> = &'a dyn Fn(&[f32]) -> Result<Vec<f32>, EncoderError>;

/// [`post_ln_block`] with the attention `attend` (the fused `[rows * seq][3d]` in,
/// `[rows * seq][d]` out). Linear layers, layer norms and GELU act on every row at once: a row's
/// result never depends on its neighbours, so this changes nothing for the oracle and gives the
/// CPU backend one large product per layer.
fn post_ln_block_with(
    math: &Math,
    layer: &Layer,
    x: &mut [f32],
    dims: &Dims,
    attend: Attend<'_>,
) -> Result<(), EncoderError> {
    let (d, eps) = (dims.hidden_size, dims.layer_norm_eps);
    let qkv = math.linear(x, d, &layer.qkv.0, Some(&layer.qkv.1))?;
    let attended = attend(&qkv)?;
    let mut h = math.linear(&attended, d, &layer.out.0, Some(&layer.out.1))?;
    math.add_layer_norm(&mut h, x, (&layer.attn_ln.0, &layer.attn_ln.1), (d, eps))?;
    let mut f = math.linear(&h, d, &layer.fc1.0, Some(&layer.fc1.1))?;
    math.gelu(&mut f);
    let mut out = math.linear(&f, dims.intermediate_size, &layer.fc2.0, Some(&layer.fc2.1))?;
    math.add_layer_norm(&mut out, &h, (&layer.mlp_ln.0, &layer.mlp_ln.1), (d, eps))?;
    x.copy_from_slice(&out);
    Ok(())
}

/// The whole model in `f32` host memory, run on `Math::Exact` (the oracle) or the CPU backend's
/// ([`crate::cpu::Cpu::encoder`]).
#[derive(Debug, Clone)]
pub struct HostEncoder {
    math: Math,
    manifest: Manifest,
    word: Vec<f32>,
    pos: Option<Vec<f32>>,
    types: Option<Vec<f32>>,
    emb_ln: Linear,
    layers: Vec<Layer>,
    relative: Option<HostRelative>,
    head: HeadWeights,
}

impl HostEncoder {
    /// Reads every tensor of `src` into `f32`; the arithmetic is the oracle's.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub fn new(src: &dyn TensorSource) -> Result<Self, WeightsError> {
        Self::with_math(src, Math::Exact)
    }

    /// [`Self::new`] on the arithmetic `math`.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub(crate) fn with_math(src: &dyn TensorSource, math: Math) -> Result<Self, WeightsError> {
        let get = |name: &str| src.tensor_f32(name);
        let pair = |w: &str, b: &str| -> Result<Linear, WeightsError> { Ok((get(w)?, get(b)?)) };
        let manifest = src.manifest().clone();
        if manifest.family.is_audio() {
            return Err(WeightsError::Mismatch(
                "an audio model runs on reference::wav2vec2".into(),
            ));
        }
        let layers = (0..manifest.dims.num_layers)
            .map(|i| Layer::read(src, i))
            .collect::<Result<_, WeightsError>>()?;
        Ok(Self {
            math,
            word: get(layout::EMB_WORD)?,
            pos: if manifest.family.has_position_table() {
                Some(get(layout::EMB_POS)?)
            } else {
                None
            },
            relative: HostRelative::new(src)?,
            types: if manifest.family.has_token_types() {
                Some(get(layout::EMB_TYPE)?)
            } else {
                None
            },
            emb_ln: pair(layout::EMB_LN_W, layout::EMB_LN_B)?,
            layers,
            head: HeadWeights::new(src, &manifest.head)?,
            manifest,
        })
    }

    /// The last hidden state `[rows][seq][d]`. With `stages`, the embedding output (`emb`) and
    /// every layer's output (`layer<k>`) are recorded.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the batch does not fit the model.
    pub fn hidden(
        &self,
        batch: &TokenBatch,
        mut stages: Option<&mut Stages>,
    ) -> Result<Vec<f32>, EncoderError> {
        batch.check(&self.manifest)?;
        let mut x = self.embed(batch)?;
        if let Some(s) = stages.as_deref_mut() {
            s.insert("emb".into(), x.clone());
        }
        let (seq, dims) = (batch.seq(), &self.manifest.dims);
        for (k, layer) in self.layers.iter().enumerate() {
            let attend = |qkv: &[f32]| self.attend(k, qkv, (seq, batch.lengths()));
            post_ln_block_with(&self.math, layer, &mut x, dims, &attend)?;
            if let Some(s) = stages.as_deref_mut() {
                s.insert(format!("layer{k}"), x.clone());
            }
        }
        Ok(x)
    }

    /// The arithmetic this model runs on.
    pub(crate) fn math(&self) -> &Math {
        &self.math
    }

    /// Word (+ token type) (+ position) embeddings, then the layer norm (`BertEmbeddings`: the
    /// type embedding is added to the word embedding first, then the position embedding);
    /// DeBERTa-v2 then zeroes the padded rows (`DebertaV2Embeddings`: `embeddings * mask`).
    fn embed(&self, batch: &TokenBatch) -> Result<Vec<f32>, EncoderError> {
        let dims = &self.manifest.dims;
        let d = dims.hidden_size;
        let mut x = Vec::with_capacity(batch.rows() * batch.seq() * d);
        for r in 0..batch.rows() {
            let ids = batch.row_ids(r);
            let positions = position_ids(self.manifest.family, ids, dims.pad_token_id);
            for (t, (&id, &p)) in ids.iter().zip(&positions).enumerate() {
                let word = &self.word[id as usize * d..(id as usize + 1) * d];
                let pos = self.pos.as_ref().map(|table| &table[p * d..(p + 1) * d]);
                let kind = batch
                    .row_types(r)
                    .and_then(|ty| ty.get(t))
                    .copied()
                    .unwrap_or(0) as usize;
                let ty = self
                    .types
                    .as_ref()
                    .map(|table| &table[kind * d..(kind + 1) * d]);
                for c in 0..d {
                    let wt = ty.map_or(word[c], |ty| word[c] + ty[c]);
                    x.push(pos.map_or(wt, |pos| wt + pos[c]));
                }
            }
        }
        let mut x =
            self.math
                .layer_norm(&x, d, (&self.emb_ln.0, &self.emb_ln.1), dims.layer_norm_eps)?;
        if self.manifest.family == Family::DebertaV2 {
            let seq = batch.seq();
            for (r, &len) in batch.lengths().iter().enumerate() {
                x[(r * seq + len) * d..(r + 1) * seq * d].fill(0.0);
            }
        }
        Ok(x)
    }

    /// Layer `k`'s attention over the batch's fused projection `qkv: [rows * seq][3d]`, `lens`
    /// valid keys per row: the plain masked attention, or MPNet's and DeBERTa-v2's relative one
    /// row by row.
    fn attend(
        &self,
        k: usize,
        qkv: &[f32],
        (seq, lens): (usize, &[usize]),
    ) -> Result<Vec<f32>, EncoderError> {
        let dims = &self.manifest.dims;
        let d = dims.hidden_size;
        match &self.relative {
            None => self.math.attention(qkv, seq, lens, (d, dims.num_heads)),
            Some(relative) => {
                let row = seq * 3 * d;
                self.math.per_row(lens.len(), |r| {
                    relative.attend(k, &qkv[r * row..(r + 1) * row], (seq, lens[r]), dims)
                })
            }
        }
    }

    /// The forward pass and the head, recording `stages` when given.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the batch does not fit the model.
    pub fn run_with_stages(
        &self,
        batch: &TokenBatch,
        stages: Option<&mut Stages>,
    ) -> Result<Output, EncoderError> {
        let hidden = self.hidden(batch, stages)?;
        Ok(heads::apply(&self.manifest, &self.head, &hidden, batch))
    }
}

impl EncoderBackend for HostEncoder {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &TokenBatch) -> Result<Output, EncoderError> {
        self.run_with_stages(batch, None)
    }
}
