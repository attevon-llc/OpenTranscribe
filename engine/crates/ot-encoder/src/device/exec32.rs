//! The FP32 mode's operations ([`crate::program::Precision::Fp32`]): the same program as the FP16 pass, with the
//! activation buffers in the arena's FP32 set, FP32 weights, FP32 cuBLASLt products (`Math::Fp32`,
//! TF32 off; the bias in the epilogue) and the FP32 entries of the kernels (`nembed_ln_f32`,
//! `nattn_deberta_rel_f32` with FP32 strided products, `nf32_add_layernorm`, `nf32_gelu_erf`).
//!
//! It covers what DeBERTa-v2's encoder and a `Tokens` readback use (GLiNER's backbone); any
//! other operation is refused, and [`super::CudaEncoder::with_precision`] refuses other families
//! before a pass runs.

use cudakit::{Epilogue, Math, Matmul, Operands, Output, Scale};
use ot_nn::kernels::deberta::DebertaInputs;
use ot_nn::kernels::embed::{EmbedIds, EmbedTables};
use ot_nn::kernels::fp32::Norm32;
use ot_nn::reference::deberta::DebertaAttention;
use ot_nn::reference::embed::EmbedShape;

use super::exec::{Exec, check, missing, view};
use crate::arena::{index, split};
use crate::error::EncoderError;
use crate::graph::PassKey;
use crate::layout;
use crate::program::{Buf, Gemm, Op};
use crate::reference::Stages;

/// The position of an activation buffer in the arena's FP32 set.
pub(super) fn single_index(buf: Buf) -> Result<usize, EncoderError> {
    index(&Buf::HALF, buf).ok_or_else(|| missing("such FP32 activation buffer"))
}

impl Exec<'_> {
    /// One operation in the FP32 mode.
    pub(super) fn op32(
        &mut self,
        op: &Op,
        key: PassKey,
        stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError> {
        match op {
            Op::Embed { .. } => self.embed32(op, key),
            Op::Linear { gemm, relu } => self.linear32(gemm, *relu),
            Op::Disentangled { .. } => self.disentangled32(op, key),
            Op::AddLayerNorm { x, dx, w, b, eps } => {
                let (wv, bv) = (self.weights.float(w)?, self.weights.float(b)?);
                let a = &mut *self.arena;
                let (xs, dxs) = split(&mut a.single, single_index(x.buf)?, single_index(dx.buf)?)
                    .ok_or_else(|| missing("distinct norm buffers"))?;
                check(x.len, xs.len())?;
                check(dx.len, dxs.len())?;
                self.device.kernels.fp32.add_layernorm(
                    self.device.runtime.stream(),
                    &mut xs.slice_mut(..x.len),
                    &mut dxs.slice_mut(..dx.len),
                    Norm32 {
                        w: &wv,
                        b: &bv,
                        eps: *eps,
                    },
                )?;
                Ok(())
            }
            Op::Gelu { x } => {
                let s = &mut self.arena.single[single_index(x.buf)?];
                check(x.len, s.len())?;
                let stream = self.device.runtime.stream();
                self.device
                    .kernels
                    .fp32
                    .gelu(stream, &mut s.slice_mut(..x.len))?;
                Ok(())
            }
            Op::Mark { stage, x } => {
                if let Some(stages) = stages {
                    let stream = self.device.runtime.stream();
                    let values = stream
                        .clone_dtoh(&view(&self.arena.single[single_index(x.buf)?], x.len)?)?;
                    stream.synchronize()?;
                    stages.insert(stage.clone(), values);
                }
                Ok(())
            }
            other => Err(EncoderError::Unsupported(format!(
                "the FP32 mode has no {}",
                op_name(other)
            ))),
        }
    }

    /// Reads an activation region of the FP32 set back.
    pub(super) fn read32(&mut self, buf: Buf, len: usize) -> Result<Vec<f32>, EncoderError> {
        let stream = self.device.runtime.stream();
        let values = stream.clone_dtoh(&view(&self.arena.single[single_index(buf)?], len)?)?;
        stream.synchronize()?;
        Ok(values)
    }

    fn embed32(&mut self, op: &Op, key: PassKey) -> Result<(), EncoderError> {
        let Op::Embed {
            out,
            positions,
            mask_padded,
            pos_offset,
            pad_position,
            eps,
            token_types,
        } = op
        else {
            return Err(EncoderError::Device("not an embedding".into()));
        };
        let w = self.weights;
        let word = w.float(layout::EMB_WORD)?;
        let pos = positions.then(|| w.float(layout::EMB_POS)).transpose()?;
        let types = token_types.then(|| w.float(layout::EMB_TYPE)).transpose()?;
        let (ln_w, ln_b) = (w.float(layout::EMB_LN_W)?, w.float(layout::EMB_LN_B)?);
        let a = &mut *self.arena;
        let t = key.tokens();
        let (ids, lens, type_ids) = (
            view(&a.ids, t)?,
            view(&a.lens, key.class)?,
            view(&a.types, t)?,
        );
        let d = out.len / t.max(1);
        let o = &mut a.single[single_index(out.buf)?];
        check(out.len, o.len())?;
        self.device.kernels.embed.launch(
            self.device.runtime.stream(),
            (
                EmbedIds {
                    ids: &ids,
                    lens: &lens,
                    type_ids: token_types.then_some(&type_ids),
                },
                EmbedTables {
                    word: &word,
                    pos: pos.as_ref(),
                    types: types.as_ref(),
                    w: &ln_w,
                    b: &ln_b,
                },
            ),
            &mut o.slice_mut(..out.len),
            EmbedShape {
                batch: key.class,
                seq: key.bucket,
                d,
                pos_offset: *pos_offset,
                pad_position: *pad_position,
                eps: *eps,
                mask_padded: *mask_padded,
            },
        )?;
        Ok(())
    }

    /// `y = x · wᵀ + b` with FP32 operands and output, the bias in cuBLASLt's epilogue (with the
    /// ReLU when asked).
    fn linear32(&mut self, g: &Gemm, relu: bool) -> Result<(), EncoderError> {
        let device = self.device;
        let gpu = device.runtime.gpu();
        let epilogue = match (g.b.is_some(), relu) {
            (true, true) => Epilogue::ReluBias,
            (true, false) => Epilogue::Bias,
            (false, true) => Epilogue::Relu,
            (false, false) => Epilogue::None,
        };
        let mut spec = Matmul::linear(g.rows, g.outputs, g.inputs, Operands::F32(Math::Fp32))
            .with_output(Output::F32)
            .with_epilogue(epilogue);
        if let Some(stride) = g.x_stride {
            spec = spec.with_strides(Some(stride), None, None);
        }
        let plan = device.plans.plan(gpu, spec)?;
        let w = self.weights.float(&g.w)?;
        let bias = g.b.as_deref().map(|b| self.weights.float(b)).transpose()?;
        let a = &mut *self.arena;
        let (x, y) = split(
            &mut a.single,
            single_index(g.x.buf)?,
            single_index(g.y.buf)?,
        )
        .ok_or_else(|| missing("distinct product buffers"))?;
        let x = view(x, g.x.len)?;
        check(g.y.len, y.len())?;
        let mut y = y.slice_mut(..g.y.len);
        match bias {
            Some(bias) => gpu.matmul_bias(&plan, Scale::OVERWRITE, &x, &w, &bias, &mut y)?,
            None => gpu.matmul(&plan, Scale::OVERWRITE, &x, &w, &mut y)?,
        }
        Ok(())
    }

    /// One chunk of the disentangled attention in FP32: rows `first..first + items`.
    fn disentangled32(&mut self, op: &Op, key: PassKey) -> Result<(), EncoderError> {
        let Op::Disentangled {
            qkv,
            out,
            d,
            head_dim,
            layer,
            positions,
            first,
            items,
        } = op
        else {
            return Err(EncoderError::Device("not a disentangled attention".into()));
        };
        let (d, seq, rows) = (*d, key.bucket, *first..first + items);
        let w = self.weights;
        let pos_q = w.float(&layout::layer(*layer, layout::part::POS_Q))?;
        let pos_k = w.float(&layout::layer(*layer, layout::part::POS_K))?;
        let index = w.index(seq)?;
        let a = &mut *self.arena;
        let scratch = a
            .rel32
            .as_mut()
            .ok_or_else(|| missing("FP32 disentangled scratch"))?;
        scratch.reshape(DebertaAttention {
            batch: *items,
            seq,
            d,
            head_dim: *head_dim,
            positions: *positions,
        })?;
        let (q, o) = split(
            &mut a.single,
            single_index(qkv.buf)?,
            single_index(out.buf)?,
        )
        .ok_or_else(|| missing("distinct attention buffers"))?;
        let (q, lens) = (view(q, qkv.len)?, view(&a.lens, key.class)?);
        check(out.len, o.len())?;
        let (qr, or) = (seq * 3 * d, seq * d);
        if rows.end * qr > q.len() || rows.end * or > out.len || rows.end > lens.len() {
            return Err(EncoderError::Device(format!(
                "rows {rows:?} of a {}-row pass",
                key.class
            )));
        }
        let inputs = DebertaInputs {
            qkv: &q.slice(rows.start * qr..rows.end * qr),
            pos_q: &pos_q,
            pos_k: &pos_k,
            index: &index,
            lens: &lens.slice(rows.clone()),
        };
        self.device.kernels.deberta.launch(
            &self.device.runtime,
            inputs,
            scratch,
            &mut o.slice_mut(rows.start * or..rows.end * or),
        )?;
        Ok(())
    }
}

/// The operation's name, for the refusal.
fn op_name(op: &Op) -> &'static str {
    match op {
        Op::Embed { .. } => "Embed",
        Op::Linear { .. } => "Linear",
        Op::Attention { .. } => "Attention",
        Op::RelBiasAttention { .. } => "RelBiasAttention",
        Op::Disentangled { .. } => "Disentangled",
        Op::AddLayerNorm { .. } => "AddLayerNorm",
        Op::Gelu { .. } => "Gelu",
        Op::Tanh { .. } => "Tanh",
        Op::LinearF32(_) => "LinearF32",
        Op::DenseF32(_) => "DenseF32",
        Op::MeanPool { .. } => "MeanPool",
        Op::L2Norm { .. } => "L2Norm",
        Op::Copy { .. } => "Copy",
        Op::Sigmoid { .. } => "Sigmoid",
        Op::Softmax { .. } => "Softmax",
        Op::Mark { .. } => "Mark",
    }
}
