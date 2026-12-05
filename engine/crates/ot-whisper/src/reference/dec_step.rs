//! A whole decoder step on the lane device state, composed from the per-kernel references of
//! [`super::dec`] and the operation references of [`super::ops`]: what the device step computes
//! (the `wdec_*` kernels around the decoder's GEMMs, layer norms and GELU), in the order
//! mimizuku's `Model::step` runs them (`src/model.rs:650-737` at `0a0aced`).
//!
//! With [`Rounding::Fp32`] it is the same arithmetic in the same order as
//! [`HostModel::step`](super::model::HostModel::step), so it is checked against `transformers`
//! FP32 (`tests/dec_step.rs`); with [`Rounding::Fp16`] it rounds where the kernels store
//! (linear outputs, layer norms, GELU, residual sums, attention), which is the device's
//! arithmetic.

use super::dec::{self, Cache, CacheRef, Capture, Cross, Rounding, RowState, StepCall, StepShape};
use super::model::{Block, HostModel};
use super::ops::{gelu_erf, layer_norm, linear};
use crate::xkv::XkvLayout;

/// The lane device state of plan section 5.0 that a step reads and writes, in host memory.
#[derive(Debug, Clone)]
pub struct LaneState {
    /// The geometry; `shape.rows` rows are stepped.
    pub shape: StepShape,
    /// `tok`, `[lane_rows][positions]`.
    pub tok: Vec<i32>,
    /// `pos`, `[lane_rows]`.
    pub pos: Vec<i32>,
    /// `flags`, `[lane_rows]`.
    pub flags: Vec<u32>,
    /// `kc`, `[layers][lane_rows][positions][d]`.
    pub kc: Vec<f32>,
    /// `vc`, as `kc`.
    pub vc: Vec<f32>,
    /// `hist`, `[lane_rows][positions]`.
    pub hist: Vec<i32>,
    /// `xslot`, `[groups]`.
    pub xslot: Vec<i32>,
    /// The K/V slots, [`XkvLayout`].
    pub xkv: Vec<f32>,
    /// Their geometry.
    pub layout: XkvLayout,
    /// The step counter.
    pub step: u32,
}

impl LaneState {
    /// An empty lane of `groups × width` rows with `slots` K/V slots for `model`; every row
    /// inactive, every token -1, every group on slot -1.
    #[must_use]
    pub fn new(model: &HostModel, groups: usize, width: usize, slots: usize) -> Self {
        let dims = model.dims();
        let lane_rows = groups * width;
        let shape = StepShape {
            rows: lane_rows,
            width,
            lane_rows,
            positions: dims.max_target_positions,
            d: dims.d_model,
            layers: dims.decoder_layers,
        };
        let layout = XkvLayout::new(dims, slots);
        let cache = shape.layers * lane_rows * shape.positions * shape.d;
        Self {
            shape,
            tok: vec![-1; lane_rows * shape.positions],
            pos: vec![0; lane_rows],
            flags: vec![0; lane_rows],
            kc: vec![0.0; cache],
            vc: vec![0.0; cache],
            hist: vec![-1; lane_rows * shape.positions],
            xslot: vec![-1; groups],
            xkv: vec![0.0; slots * layout.slot_elements()],
            layout,
            step: 0,
        }
    }

    /// Projects one window's encoder output `[frames][d]` through every decoder layer's fused
    /// K/V weights and packs it into `slot`, as `wenc_xkv_pack` does after the GEMM.
    pub fn load_window(
        &mut self,
        model: &HostModel,
        enc_out: &[f32],
        slot: usize,
        rounding: Rounding,
    ) {
        let d = self.shape.d;
        for (layer, block) in model.dec_blocks.iter().enumerate() {
            let gemm = rounded(
                linear(enc_out, d, &block.xkv.0, Some(&block.xkv.1)),
                rounding,
            );
            self.layout.pack(&gemm, slot, layer, &mut self.xkv);
        }
    }

    /// Runs one decoder step over the first `shape.rows` rows and returns their logits
    /// `[rows][vocab]`; rows that are not live get the logits of a zero embedding. Does not
    /// advance: [`dec::advance`] does, after the search.
    #[must_use]
    pub fn step(&mut self, model: &HostModel, rounding: Rounding) -> Vec<f32> {
        let shape = self.shape;
        let d = shape.d;
        let rows = RowState {
            tok: &self.tok,
            pos: &self.pos,
            flags: &self.flags,
        };
        let ln =
            |x: &[f32], w: &(Vec<f32>, Vec<f32>)| rounded(layer_norm(x, d, &w.0, &w.1), rounding);
        let lin = |x: &[f32], inputs: usize, w: &(Vec<f32>, Vec<f32>)| {
            rounded(linear(x, inputs, &w.0, Some(&w.1)), rounding)
        };
        let mut call = StepCall {
            rows,
            shape,
            rounding,
            layer: 0,
        };
        let mut x = vec![0.0; shape.rows * d];
        dec::embed(&call, &model.embed, &model.dec_pos, &mut x);
        let cross = Cross {
            xkv: &self.xkv,
            layout: self.layout,
            xslot: &self.xslot,
        };
        for (layer, block) in model.dec_blocks.iter().enumerate() {
            call.layer = layer;
            let qkv = lin(&ln(&x, &block.attn_ln), d, &block.qkv);
            let mut cache = Cache {
                kc: &mut self.kc,
                vc: &mut self.vc,
                hist: &mut self.hist,
            };
            dec::kv_write(&call, &qkv, &mut cache);
            let mut att = vec![0.0; shape.rows * d];
            let cache = CacheRef {
                kc: &self.kc,
                vc: &self.vc,
                hist: &self.hist,
            };
            dec::self_attn(&call, &qkv, &cache, &mut att);
            residual(&mut x, &lin(&att, d, &block.out), rounding);

            let q = lin(&ln(&x, &block.xattn_ln), d, &block.xq);
            let mut att = vec![0.0; shape.rows * d];
            dec::cross_attn(&call, &q, &cross, None::<&mut Capture<'_>>, &mut att);
            residual(&mut x, &lin(&att, d, &block.xout), rounding);
            mlp(model, block, &mut x, rounding);
        }
        let out = ln(&x, &model.dec_ln);
        rounded(linear(&out, d, &model.embed, None), rounding)
    }
}

/// `x += fc2(gelu(fc1(layer_norm(x))))`, rounded where the kernels store.
fn mlp(model: &HostModel, block: &Block, x: &mut [f32], rounding: Rounding) {
    let d = model.dims().d_model;
    let h = rounded(layer_norm(x, d, &block.mlp_ln.0, &block.mlp_ln.1), rounding);
    let f = linear(&h, d, &block.fc1.0, Some(&block.fc1.1));
    let f: Vec<f32> = f
        .into_iter()
        .map(|v| rounding.apply(gelu_erf(rounding.apply(v))))
        .collect();
    let y = linear(
        &f,
        model.dims().decoder_ffn_dim,
        &block.fc2.0,
        Some(&block.fc2.1),
    );
    residual(x, &rounded(y, rounding), rounding);
}

/// The residual add, `x = round(x + y)`, as `wenc_add_layernorm` stores it.
fn residual(x: &mut [f32], y: &[f32], rounding: Rounding) {
    for (a, b) in x.iter_mut().zip(y) {
        *a = rounding.apply(*a + *b);
    }
}

fn rounded(mut v: Vec<f32>, rounding: Rounding) -> Vec<f32> {
    if rounding == Rounding::Fp16 {
        v.iter_mut().for_each(|x| *x = rounding.apply(*x));
    }
    v
}
