//! The decoder of the host reference: cross K/V, one step over a KV cache, teacher forcing.
//!
//! A step computes one position for one row, as the device step does (`wdec_*`); teacher
//! forcing is those steps in order, which is the same arithmetic as `transformers`' full causal
//! pass because a causal row attends to exactly the keys the cache holds at that step.

use super::encoder::split_columns;
use super::{HostModel, ModelError, Stages};
use crate::reference::ops::{Attention, add_inplace, layer_norm, linear};
use crate::reference::search::LogitSource;

/// One window's cross-attention keys and values, per decoder layer `[max_source_positions][d]`:
/// what `wenc_xkv_pack` writes into a K/V slot.
#[derive(Debug, Clone)]
pub struct CrossKv {
    k: Vec<Vec<f32>>,
    v: Vec<Vec<f32>>,
}

impl CrossKv {
    /// Cross K/V from each decoder layer's keys and values, `[max_source_positions][d]`: what
    /// the CPU backend ([`crate::cpu`]) computes with its own products.
    pub(crate) fn from_layers(k: Vec<Vec<f32>>, v: Vec<Vec<f32>>) -> Self {
        Self { k, v }
    }

    /// Keys and values of decoder layer `layer`.
    pub(crate) fn layer(&self, layer: usize) -> Option<(&[f32], &[f32])> {
        Some((self.k.get(layer)?, self.v.get(layer)?))
    }
}

/// One row's self-attention cache: per decoder layer, keys and values `[positions][d]`.
#[derive(Debug, Clone, Default)]
pub struct DecoderCache {
    k: Vec<Vec<f32>>,
    v: Vec<Vec<f32>>,
    len: usize,
}

impl DecoderCache {
    /// Positions held.
    #[must_use]
    pub fn len(&self) -> usize {
        self.len
    }

    /// Whether no position is held.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// A cache holding `len` positions: per layer, keys `k[l]` and values `v[l]`, `[len][d]`.
    /// The decode lane's host reference gathers a row's history into one.
    pub(crate) fn from_layers(k: Vec<Vec<f32>>, v: Vec<Vec<f32>>, len: usize) -> Self {
        Self { k, v, len }
    }

    /// Keys and values of `layer` at position `pos`, `[d]` each.
    pub(crate) fn position(&self, layer: usize, pos: usize, d: usize) -> (&[f32], &[f32]) {
        let range = pos * d..(pos + 1) * d;
        (&self.k[layer][range.clone()], &self.v[layer][range])
    }

    /// Keeps the first `len` positions.
    pub fn truncate(&mut self, len: usize, d: usize) {
        if len < self.len {
            for layer in self.k.iter_mut().chain(self.v.iter_mut()) {
                layer.truncate(len * d);
            }
            self.len = len;
        }
    }
}

/// Everything one step computes for its position.
#[derive(Debug, Clone)]
pub struct StepOutput {
    /// Token embedding plus position, `[d]`.
    pub embed: Vec<f32>,
    /// Each decoder layer's output, `[d]`.
    pub layer_outs: Vec<Vec<f32>>,
    /// After the final layer norm, `[d]`.
    pub dec_out: Vec<f32>,
    /// Logits over the vocabulary (the tied embedding as output projection).
    pub logits: Vec<f32>,
    /// Each layer's cross-attention probabilities, `[heads][max_source_positions]`.
    pub cross_probs: Vec<Vec<f32>>,
}

impl HostModel {
    /// The cross-attention K and V of every decoder layer, from the encoder output.
    #[must_use]
    pub fn cross_kv(&self, enc_out: &[f32]) -> CrossKv {
        let d = self.dims.d_model;
        let (mut k, mut v) = (Vec::new(), Vec::new());
        for block in &self.dec_blocks {
            let [bk, bv] =
                split_columns::<2>(&linear(enc_out, d, &block.xkv.0, Some(&block.xkv.1)), d);
            k.push(bk);
            v.push(bv);
        }
        CrossKv { k, v }
    }

    /// An empty self-attention cache for this model.
    #[must_use]
    pub fn new_cache(&self) -> DecoderCache {
        let layers = self.dims.decoder_layers;
        DecoderCache {
            k: vec![Vec::new(); layers],
            v: vec![Vec::new(); layers],
            len: 0,
        }
    }

    /// Decodes `token` at the cache's next position and appends its keys and values.
    ///
    /// # Errors
    ///
    /// [`ModelError::Token`] for an id outside the vocabulary and [`ModelError::Position`] when
    /// the cache is full.
    pub fn step(
        &self,
        cache: &mut DecoderCache,
        xkv: &CrossKv,
        token: u32,
    ) -> Result<StepOutput, ModelError> {
        let d = self.dims.d_model;
        let pos = cache.len;
        if pos >= self.dims.max_target_positions {
            return Err(ModelError::Position(pos));
        }
        let t = token as usize;
        let row = self
            .embed
            .get(t * d..(t + 1) * d)
            .ok_or(ModelError::Token(token))?;
        let mut x = row.to_vec();
        add_inplace(&mut x, &self.dec_pos[pos * d..(pos + 1) * d]);
        let embed = x.clone();
        let heads = self.dims.decoder_attention_heads;
        let (mut layer_outs, mut cross_probs) = (Vec::new(), Vec::new());
        for (l, block) in self.dec_blocks.iter().enumerate() {
            let h = layer_norm(&x, d, &block.attn_ln.0, &block.attn_ln.1);
            let [q, k, v] = split_columns::<3>(&linear(&h, d, &block.qkv.0, Some(&block.qkv.1)), d);
            cache.k[l].extend_from_slice(&k);
            cache.v[l].extend_from_slice(&v);
            let attended = Attention {
                q: &q,
                k: &cache.k[l],
                v: &cache.v[l],
                d,
                heads,
            }
            .run(None);
            add_inplace(
                &mut x,
                &linear(&attended, d, &block.out.0, Some(&block.out.1)),
            );

            let h = layer_norm(&x, d, &block.xattn_ln.0, &block.xattn_ln.1);
            let q = linear(&h, d, &block.xq.0, Some(&block.xq.1));
            let mut probs = Vec::new();
            let attended = Attention {
                q: &q,
                k: &xkv.k[l],
                v: &xkv.v[l],
                d,
                heads,
            }
            .run(Some(&mut probs));
            add_inplace(
                &mut x,
                &linear(&attended, d, &block.xout.0, Some(&block.xout.1)),
            );
            cross_probs.push(probs);

            self.mlp(block, &mut x, self.dims.decoder_ffn_dim);
            layer_outs.push(x.clone());
        }
        cache.len += 1;
        let dec_out = layer_norm(&x, d, &self.dec_ln.0, &self.dec_ln.1);
        let logits = linear(&dec_out, d, &self.embed, None);
        Ok(StepOutput {
            embed,
            layer_outs,
            dec_out,
            logits,
            cross_probs,
        })
    }

    /// A teacher-forced pass over `tokens`, every stage recorded under the oracle's names;
    /// `dec_cross_attn<k>` is `[heads][tokens][max_source_positions]`.
    ///
    /// # Errors
    ///
    /// The errors of [`Self::step`].
    pub fn teacher_forced(&self, xkv: &CrossKv, tokens: &[u32]) -> Result<Stages, ModelError> {
        let mut cache = self.new_cache();
        let steps = tokens
            .iter()
            .map(|t| self.step(&mut cache, xkv, *t))
            .collect::<Result<Vec<_>, _>>()?;
        let mut stages = Stages::new();
        let concat = |f: &dyn Fn(&StepOutput) -> &[f32]| {
            steps
                .iter()
                .flat_map(|s| f(s).to_vec())
                .collect::<Vec<f32>>()
        };
        stages.insert("dec_embed".into(), concat(&|s| &s.embed));
        stages.insert("dec_out".into(), concat(&|s| &s.dec_out));
        stages.insert("logits".into(), concat(&|s| &s.logits));
        let (heads, frames) = (
            self.dims.decoder_attention_heads,
            self.dims.max_source_positions,
        );
        for l in 0..self.dims.decoder_layers {
            stages.insert(format!("dec_layer{l}_out"), concat(&|s| &s.layer_outs[l]));
            let mut probs = Vec::with_capacity(heads * steps.len() * frames);
            for h in 0..heads {
                for s in &steps {
                    probs.extend_from_slice(&s.cross_probs[l][h * frames..(h + 1) * frames]);
                }
            }
            stages.insert(format!("dec_cross_attn{l}"), probs);
        }
        Ok(stages)
    }
}

/// The host model as a [`LogitSource`] for one window: it keeps a KV cache for the last
/// sequence it was asked about and recomputes only past the common prefix, so greedy decoding
/// costs one step per token and beam search one step per beam per token.
#[derive(Debug)]
pub struct HostDecoder<'m> {
    model: &'m HostModel,
    xkv: CrossKv,
    cache: DecoderCache,
    tokens: Vec<u32>,
    logits: Vec<f32>,
    error: Option<ModelError>,
}

impl<'m> HostDecoder<'m> {
    /// A decoder over one window's encoder output.
    #[must_use]
    pub fn new(model: &'m HostModel, enc_out: &[f32]) -> Self {
        Self {
            model,
            xkv: model.cross_kv(enc_out),
            cache: model.new_cache(),
            tokens: Vec::new(),
            logits: Vec::new(),
            error: None,
        }
    }

    /// The first error a [`LogitSource::logits`] call met. That trait cannot return one, so a
    /// failed call returns NaN logits and the caller must check here after decoding.
    pub fn take_error(&mut self) -> Option<ModelError> {
        self.error.take()
    }

    fn advance(&mut self, tokens: &[u32]) -> Result<Vec<f32>, ModelError> {
        let common = self
            .tokens
            .iter()
            .zip(tokens)
            .take_while(|(a, b)| a == b)
            .count();
        if common == tokens.len() && common == self.tokens.len() && !self.logits.is_empty() {
            return Ok(self.logits.clone());
        }
        let keep = common.min(tokens.len().saturating_sub(1));
        self.cache.truncate(keep, self.model.dims.d_model);
        self.tokens.truncate(keep);
        self.logits.clear();
        for token in &tokens[keep..] {
            self.logits = self.model.step(&mut self.cache, &self.xkv, *token)?.logits;
            self.tokens.push(*token);
        }
        Ok(self.logits.clone())
    }
}

impl LogitSource for HostDecoder<'_> {
    fn logits(&mut self, tokens: &[u32]) -> Vec<f32> {
        match self.advance(tokens) {
            Ok(logits) => logits,
            Err(error) => {
                self.error.get_or_insert(error);
                self.tokens.clear();
                self.cache.truncate(0, self.model.dims.d_model);
                vec![f32::NAN; self.model.dims.vocab_size]
            }
        }
    }
}
