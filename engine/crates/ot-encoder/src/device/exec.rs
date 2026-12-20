//! The CUDA `Executor`: each [`Op`] as a kernel launch or a cuBLASLt product, and each pass
//! shape recorded once as a CUDA graph.
//!
//! **Products (WN plan F7, cudakit guide section 5).** A linear layer with a bias is
//! `wenc_fill_bias` then the product accumulated onto it (β = 1), PyTorch's `addmm` rounding,
//! exactly as `ot_whisper::cuda::gemm` (the epilogue's bias add rounds differently on some
//! shapes, so the encoders keep this form: `addmm_f16`); DistilBERT's `pre_classifier` adds
//! cuBLASLt's ReLU epilogue, which applies to `α·A·B + β·C`. The classifier is FP16 operands with
//! FP32 output and cuBLASLt's bias epilogue (an FP32 bias, as cudakit requires for FP32 output); a
//! sentence-transformers `Dense` layer is an FP32 product. The first-token rows of the pooler are
//! read in place with a row stride (`Matmul::with_strides`). Plans come from the device's
//! `MatmulCache` with no tuning, so a new shape needs no stream work and may be met inside a
//! capture.
//!
//! **Graphs (cudakit guide section 6).** The first run of a [`PassKey`] is eager (it plans every
//! product and its result is used), then the same operations are captured; later runs refill
//! the inputs and replay. A stage run is always eager, reading each [`Op::Mark`] back.

use cudakit::cudarc::driver::{CudaSlice, CudaView};
use cudakit::{Epilogue, Graph, Math, Matmul, MatmulPlan, Operands, Output, Scale};
use half::f16;
use ot_nn::kernels::Act;
use ot_nn::kernels::deberta::{DebertaInputs, DebertaScratch};
use ot_nn::kernels::embed::{EmbedIds, EmbedTables};
use ot_nn::reference::attn::LenAttention;
use ot_nn::reference::deberta::DebertaAttention;
use ot_nn::reference::embed::EmbedShape;
use ot_whisper::kernels::enc::Norm;

use super::weights::DeviceWeights;
use super::{EncoderDevice, addmm_f16};
use crate::arena::{DeviceArena, index, split};
use crate::error::EncoderError;
use crate::graph::{GraphSlots, PassKey};
use crate::layout;
use crate::program::{Buf, Executor, Gemm, Op, PassInputs, Precision, Program, Region};
use crate::reference::Stages;

/// How a pass is launched.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Launch {
    /// One captured graph per pass shape: the default.
    Graphs,
    /// Every operation queued one by one, for comparison with the graphs.
    Eager,
}

/// One pass's view of the device: the shared arena (locked by the caller for the whole pass),
/// one model's weights and its graphs.
pub(crate) struct Exec<'a> {
    pub(crate) device: &'a EncoderDevice,
    pub(crate) arena: &'a mut DeviceArena,
    pub(crate) weights: &'a DeviceWeights,
    pub(crate) graphs: &'a mut GraphSlots<Graph>,
    pub(crate) launch: Launch,
    /// The model's precision: [`Precision::Fp32`] runs every operation through `exec32`.
    pub(crate) precision: Precision,
}

pub(super) fn missing(what: &str) -> EncoderError {
    EncoderError::Device(format!("the arena has no {what}"))
}

fn half_index(buf: Buf) -> Result<usize, EncoderError> {
    index(&Buf::HALF, buf).ok_or_else(|| missing("such FP16 buffer"))
}

fn float_index(buf: Buf) -> Result<usize, EncoderError> {
    index(&Buf::FLOAT, buf).ok_or_else(|| missing("such FP32 buffer"))
}

/// The position of an activation buffer in one of the arena's sets.
pub(super) type Slot = fn(Buf) -> Result<usize, EncoderError>;

/// One activation precision's buffers in the arena and the model's weights at that precision:
/// FP16 (`u16`, here) or the FP32 mode's (`f32`, in `exec32`), so an operation whose launch is
/// generic over [`Act`] is written once for both.
pub(super) trait ActSet: Act {
    /// What the refusal calls the set's disentangled scratch when it is missing.
    const SCRATCH: &'static str;
    /// The model's weight `name` at this precision.
    fn weight<'w>(w: &'w DeviceWeights, name: &str) -> Result<CudaView<'w, Self>, EncoderError>;
    /// The set's buffers in `a`.
    fn parts(a: &mut DeviceArena) -> ActParts<'_, Self>;
    /// The position of an activation buffer in the set.
    fn slot(buf: Buf) -> Result<usize, EncoderError>;
}

/// The arena fields one operation of an [`ActSet`] borrows at once.
pub(super) struct ActParts<'a, T: Act> {
    pub(super) buffers: &'a mut [CudaSlice<T>; 4],
    pub(super) scratch: &'a mut Option<DebertaScratch<T>>,
    pub(super) lens: &'a CudaSlice<u32>,
}

impl ActSet for u16 {
    const SCRATCH: &'static str = "disentangled scratch";

    fn weight<'w>(w: &'w DeviceWeights, name: &str) -> Result<CudaView<'w, u16>, EncoderError> {
        w.half(name)
    }

    fn parts(a: &mut DeviceArena) -> ActParts<'_, u16> {
        ActParts {
            buffers: &mut a.half,
            scratch: &mut a.rel,
            lens: &a.lens,
        }
    }

    fn slot(buf: Buf) -> Result<usize, EncoderError> {
        half_index(buf)
    }
}

/// The first `len` elements of `slice` as a view.
pub(super) fn view<T>(slice: &CudaSlice<T>, len: usize) -> Result<CudaView<'_, T>, EncoderError> {
    if len > slice.len() {
        return Err(EncoderError::Device(format!(
            "{len} elements of a {}-element buffer",
            slice.len()
        )));
    }
    Ok(slice.slice(..len))
}

pub(super) fn check(len: usize, slice_len: usize) -> Result<(), EncoderError> {
    if len > slice_len {
        return Err(EncoderError::Device(format!(
            "{len} elements of a {slice_len}-element buffer"
        )));
    }
    Ok(())
}

impl Exec<'_> {
    fn enqueue(
        &mut self,
        program: &Program,
        mut stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError> {
        for op in &program.ops {
            self.op(op, program.key, stages.as_deref_mut())?;
        }
        Ok(())
    }

    fn capture(&mut self, program: &Program) -> Result<Graph, EncoderError> {
        let device = self.device;
        // SAFETY: every buffer the pass touches is allocated before the capture and stays at
        // its address while the graph can be launched: the arena's buffers until its next
        // generation (`GraphSlots::get` drops a graph of an older generation before any launch,
        // and the arena lock is held through capture and every replay), the model's weights for
        // the model's life (the graphs are a field of the `CudaEncoder` declared before its
        // weights, so they drop first), and the device's plans and kernels behind the `Arc` the
        // model holds. Every buffer is used on the runtime's one stream only, and `enqueue`
        // returns errors rather than panicking.
        unsafe {
            device
                .runtime
                .gpu()
                .capture_nonempty(|| -> Result<(), EncoderError> { self.enqueue(program, None) })
        }
    }

    fn op(
        &mut self,
        op: &Op,
        key: PassKey,
        stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError> {
        if self.precision == Precision::Fp32 {
            return self.op32(op, key, stages);
        }
        let device = self.device;
        let stream = device.runtime.stream();
        let k = &device.kernels;
        match op {
            Op::Embed { .. } => self.embed(op, key)?,
            Op::Linear { gemm, relu } => self.linear(gemm, *relu)?,
            Op::LinearF32(gemm) => self.classifier(gemm)?,
            Op::DenseF32(gemm) => self.dense(gemm)?,
            Op::Attention { .. } | Op::RelBiasAttention { .. } => self.attention(op, key)?,
            Op::Disentangled { .. } => self.disentangled::<u16>(op, key)?,
            Op::AddLayerNorm { .. } => self.add_layernorm(op)?,
            Op::Gelu { x } | Op::Tanh { x } => {
                let s = &mut self.arena.half[half_index(x.buf)?];
                check(x.len, s.len())?;
                let mut v = s.slice_mut(..x.len);
                if matches!(op, Op::Gelu { .. }) {
                    k.gelu.launch(stream, &mut v)?;
                } else {
                    k.pool.cls_tanh(stream, &mut v)?;
                }
            }
            Op::MeanPool { .. } => self.mean_pool(op, key)?,
            Op::L2Norm { x, d } => {
                let s = &mut self.arena.float[float_index(x.buf)?];
                check(x.len, s.len())?;
                k.pool.l2norm(stream, &mut s.slice_mut(..x.len), *d)?;
            }
            Op::Sigmoid { x } | Op::Softmax { x, .. } => {
                let s = &mut self.arena.float[float_index(x.buf)?];
                check(x.len, s.len())?;
                let mut v = s.slice_mut(..x.len);
                match op {
                    Op::Softmax { n, .. } => k.head.softmax(stream, &mut v, *n)?,
                    _ => k.head.sigmoid(stream, &mut v)?,
                }
            }
            Op::Copy { from, to } => {
                let a = &mut *self.arena;
                let (f, t) = split(&mut a.float, float_index(from.buf)?, float_index(to.buf)?)
                    .ok_or_else(|| missing("distinct copy buffers"))?;
                let f = view(f, from.len)?;
                check(to.len, t.len())?;
                check(from.len, to.len)?;
                stream.memcpy_dtod(&f, &mut t.slice_mut(..to.len))?;
            }
            Op::Mark { stage, x } => {
                if let Some(stages) = stages {
                    let bits =
                        stream.clone_dtoh(&view(&self.arena.half[half_index(x.buf)?], x.len)?)?;
                    stream.synchronize()?;
                    let values = bits
                        .into_iter()
                        .map(|b| f16::from_bits(b).to_f32())
                        .collect();
                    stages.insert(stage.clone(), values);
                }
            }
        }
        Ok(())
    }

    fn attention(&mut self, op: &Op, key: PassKey) -> Result<(), EncoderError> {
        let (qkv, out, d, head_dim, scale, table) = match op {
            Op::Attention {
                qkv,
                out,
                d,
                head_dim,
                scale,
            } => (qkv, out, d, *head_dim, scale, None),
            Op::RelBiasAttention {
                qkv,
                out,
                d,
                head_dim,
                scale,
                table,
            } => (
                qkv,
                out,
                d,
                *head_dim,
                scale,
                Some(self.weights.float(table)?),
            ),
            _ => return Err(EncoderError::Device("not an attention".into())),
        };
        let a = &mut *self.arena;
        let (q, o) = split(&mut a.half, half_index(qkv.buf)?, half_index(out.buf)?)
            .ok_or_else(|| missing("distinct attention buffers"))?;
        let (q, lens) = (view(q, qkv.len)?, view(&a.lens, key.class)?);
        check(out.len, o.len())?;
        let shape = LenAttention {
            batch: key.class,
            seq: key.bucket,
            d: *d,
            head_dim,
            scale: *scale,
        };
        let (attn, stream) = (&self.device.kernels.attn, self.device.runtime.stream());
        let mut o = o.slice_mut(..out.len);
        match table {
            None => attn.launch(stream, (&q, &lens), &mut o, shape)?,
            Some(bias) => attn.launch_relbias(stream, (&q, &lens, &bias), &mut o, shape)?,
        }
        Ok(())
    }

    /// One chunk of DeBERTa-v2's disentangled attention: the pass's rows
    /// `first..first + items` through the shared scratch, in the activation set of `T` (FP16, or
    /// the FP32 mode's).
    pub(super) fn disentangled<T: ActSet>(
        &mut self,
        op: &Op,
        key: PassKey,
    ) -> Result<(), EncoderError> {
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
        let pos_q = T::weight(w, &layout::layer(*layer, layout::part::POS_Q))?;
        let pos_k = T::weight(w, &layout::layer(*layer, layout::part::POS_K))?;
        let index = w.index(seq)?;
        let ActParts {
            buffers,
            scratch,
            lens,
        } = T::parts(self.arena);
        let scratch = scratch.as_mut().ok_or_else(|| missing(T::SCRATCH))?;
        scratch.reshape(DebertaAttention {
            batch: *items,
            seq,
            d,
            head_dim: *head_dim,
            positions: *positions,
        })?;
        let (q, o) = split(buffers, T::slot(qkv.buf)?, T::slot(out.buf)?)
            .ok_or_else(|| missing("distinct attention buffers"))?;
        let (q, lens) = (view(q, qkv.len)?, view(lens, key.class)?);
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

    fn add_layernorm(&mut self, op: &Op) -> Result<(), EncoderError> {
        let Op::AddLayerNorm { x, dx, w, b, eps } = op else {
            return Err(EncoderError::Device("not a layer norm".into()));
        };
        let (wv, bv) = (self.weights.half(w)?, self.weights.half(b)?);
        let a = &mut *self.arena;
        let (xs, dxs) = split(&mut a.half, half_index(x.buf)?, half_index(dx.buf)?)
            .ok_or_else(|| missing("distinct norm buffers"))?;
        check(x.len, xs.len())?;
        check(dx.len, dxs.len())?;
        let norm = Norm {
            w: &wv,
            b: &bv,
            eps: *eps,
        };
        self.device.kernels.glue.add_layernorm(
            self.device.runtime.stream(),
            &mut xs.slice_mut(..x.len),
            &mut dxs.slice_mut(..dx.len),
            norm,
        )?;
        Ok(())
    }

    fn mean_pool(&mut self, op: &Op, key: PassKey) -> Result<(), EncoderError> {
        let Op::MeanPool {
            first_only,
            x,
            out,
            seq,
            d,
        } = op
        else {
            return Err(EncoderError::Device("not a pooling".into()));
        };
        let a = &mut *self.arena;
        let lens = if *first_only { &a.ones } else { &a.lens };
        let (xv, lens) = (
            view(&a.half[half_index(x.buf)?], x.len)?,
            view(lens, key.class)?,
        );
        let o = &mut a.float[float_index(out.buf)?];
        check(out.len, o.len())?;
        self.device.kernels.pool.mean(
            self.device.runtime.stream(),
            (&xv, &lens),
            &mut o.slice_mut(..out.len),
            (*seq, *d),
        )?;
        Ok(())
    }

    fn embed(&mut self, op: &Op, key: PassKey) -> Result<(), EncoderError> {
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
        let word = w.half(layout::EMB_WORD)?;
        let pos = if *positions {
            Some(w.half(layout::EMB_POS)?)
        } else {
            None
        };
        let (ln_w, ln_b) = (w.half(layout::EMB_LN_W)?, w.half(layout::EMB_LN_B)?);
        let types = if *token_types {
            Some(w.half(layout::EMB_TYPE)?)
        } else {
            None
        };
        let a = &mut *self.arena;
        let t = key.tokens();
        let (ids, lens, type_ids) = (
            view(&a.ids, t)?,
            view(&a.lens, key.class)?,
            view(&a.types, t)?,
        );
        let d = out.len / t.max(1);
        let o = &mut a.half[half_index(out.buf)?];
        check(out.len, o.len())?;
        let inputs = EmbedIds {
            ids: &ids,
            lens: &lens,
            type_ids: token_types.then_some(&type_ids),
        };
        let tables = EmbedTables {
            word: &word,
            pos: pos.as_ref(),
            types: types.as_ref(),
            w: &ln_w,
            b: &ln_b,
        };
        let shape = EmbedShape {
            batch: key.class,
            seq: key.bucket,
            d,
            pos_offset: *pos_offset,
            pad_position: *pad_position,
            eps: *eps,
            mask_padded: *mask_padded,
        };
        self.device.kernels.embed.launch(
            self.device.runtime.stream(),
            (inputs, tables),
            &mut o.slice_mut(..out.len),
            shape,
        )?;
        Ok(())
    }

    fn spec(g: &Gemm, operands: Operands, output: Output) -> Matmul {
        let spec = Matmul::linear(g.rows, g.outputs, g.inputs, operands).with_output(output);
        match g.x_stride {
            Some(stride) => spec.with_strides(Some(stride), None, None),
            None => spec,
        }
    }

    fn linear(&mut self, g: &Gemm, relu: bool) -> Result<(), EncoderError> {
        let device = self.device;
        let gpu = device.runtime.gpu();
        let mut spec = Self::spec(g, Operands::F16, Output::F16);
        if relu {
            spec = spec.with_epilogue(Epilogue::Relu);
        }
        let plan = device.plans.plan(gpu, spec)?;
        let w = self.weights.half(&g.w)?;
        let bias = g.b.as_deref().map(|b| self.weights.half(b)).transpose()?;
        let a = &mut *self.arena;
        let (x, y) = split(&mut a.half, half_index(g.x.buf)?, half_index(g.y.buf)?)
            .ok_or_else(|| missing("distinct product buffers"))?;
        let x = view(x, g.x.len)?;
        check(g.y.len, y.len())?;
        let mut y = y.slice_mut(..g.y.len);
        addmm_f16(
            (gpu, &device.kernels.glue),
            &plan,
            (&x, &w, bias.as_ref()),
            &mut y,
            g.outputs,
        )
    }

    fn classifier(&mut self, g: &Gemm) -> Result<(), EncoderError> {
        let device = self.device;
        let gpu = device.runtime.gpu();
        let spec = Self::spec(g, Operands::F16, Output::F32).with_epilogue(Epilogue::Bias);
        let plan = device.plans.plan(gpu, spec)?;
        let w = self.weights.half(&g.w)?;
        let bias_name = g.b.as_deref().ok_or_else(|| missing("classifier bias"))?;
        let bias = self.weights.float(bias_name)?;
        let a = &mut *self.arena;
        let x = view(&a.half[half_index(g.x.buf)?], g.x.len)?;
        let y = &mut a.float[float_index(g.y.buf)?];
        check(g.y.len, y.len())?;
        gpu.matmul_bias(
            &plan,
            Scale::OVERWRITE,
            &x,
            &w,
            &bias,
            &mut y.slice_mut(..g.y.len),
        )?;
        Ok(())
    }

    fn dense(&mut self, g: &Gemm) -> Result<(), EncoderError> {
        let device = self.device;
        let gpu = device.runtime.gpu();
        let mut spec = Self::spec(g, Operands::F32(Math::Fp32), Output::F32);
        if g.b.is_some() {
            spec = spec.with_epilogue(Epilogue::Bias);
        }
        let plan = device.plans.plan(gpu, spec)?;
        product_f32(
            (device, self.weights),
            g,
            &plan,
            (&mut self.arena.float, float_index),
            "distinct dense buffers",
        )
    }
}

/// `y = x · wᵀ` (with the bias when `g` has one) through `plan` with FP32 operands and
/// output, `x` and `y` in `set` at the positions `slot` gives (the dense pair, or the FP32
/// mode's activation set); `distinct` names the refusal when they are the same buffer.
pub(super) fn product_f32(
    (device, weights): (&EncoderDevice, &DeviceWeights),
    g: &Gemm,
    plan: &MatmulPlan,
    (set, slot): (&mut [CudaSlice<f32>], Slot),
    distinct: &str,
) -> Result<(), EncoderError> {
    let gpu = device.runtime.gpu();
    let w = weights.float(&g.w)?;
    let bias = g.b.as_deref().map(|b| weights.float(b)).transpose()?;
    let (x, y) = split(set, slot(g.x.buf)?, slot(g.y.buf)?).ok_or_else(|| missing(distinct))?;
    let x = view(x, g.x.len)?;
    check(g.y.len, y.len())?;
    let mut y = y.slice_mut(..g.y.len);
    match bias {
        Some(bias) => gpu.matmul_bias(plan, Scale::OVERWRITE, &x, &w, &bias, &mut y)?,
        None => gpu.matmul(plan, Scale::OVERWRITE, &x, &w, &mut y)?,
    }
    Ok(())
}

impl Executor for Exec<'_> {
    fn upload(&mut self, inputs: &PassInputs) -> Result<(), EncoderError> {
        let stream = self.device.runtime.stream();
        let a = &mut *self.arena;
        let (t, c) = (inputs.ids.len(), inputs.lens.len());
        check(t, a.ids.len())?;
        check(c, a.lens.len())?;
        stream.memcpy_htod(&inputs.ids, &mut a.ids.slice_mut(..t))?;
        stream.memcpy_htod(&inputs.lens, &mut a.lens.slice_mut(..c))?;
        if let Some(types) = &inputs.type_ids {
            check(types.len(), a.types.len())?;
            stream.memcpy_htod(types, &mut a.types.slice_mut(..types.len()))?;
        }
        Ok(())
    }

    fn execute(
        &mut self,
        program: &Program,
        stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError> {
        if stages.is_some() || self.launch == Launch::Eager {
            return self.enqueue(program, stages);
        }
        let generation = self.arena.generation();
        if let Some(graph) = self.graphs.get(program.key, generation) {
            graph.launch()?;
            return Ok(());
        }
        self.enqueue(program, None)?;
        let graph = self.capture(program)?;
        self.graphs.insert(program.key, generation, graph);
        Ok(())
    }

    fn read(&mut self, region: Region) -> Result<Vec<f32>, EncoderError> {
        if self.precision == Precision::Fp32 && !region.buf.is_f32() {
            return self.read32(region.buf, region.len);
        }
        let stream = self.device.runtime.stream();
        if !region.buf.is_f32() {
            let bits = stream.clone_dtoh(&view(
                &self.arena.half[half_index(region.buf)?],
                region.len,
            )?)?;
            stream.synchronize()?;
            return Ok(bits
                .into_iter()
                .map(|b| f16::from_bits(b).to_f32())
                .collect());
        }
        let values = stream.clone_dtoh(&view(
            &self.arena.float[float_index(region.buf)?],
            region.len,
        )?)?;
        stream.synchronize()?;
        Ok(values)
    }
}
