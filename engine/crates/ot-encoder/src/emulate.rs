//! The device pass on the host: an [`Executor`] that runs a [`Program`] with each kernel's host
//! reference (`ot_nn::reference`, `ot_whisper::reference`) in place of the launch.
//!
//! It is the fake device of the CPU tests (plan section 7.3, RF-E2: "graph/shape bookkeeping
//! against the host reference on fake device traits") and the bench's bisecting tool, in two
//! precisions:
//!
//! - [`Precision::Fp16`]: the device's arithmetic. Weights and activations are rounded to FP16
//!   where the device stores them, products accumulate in `f64` and round once, as
//!   `ot_whisper::reference::enc` does for the Whisper kernels.
//! - [`Precision::Fp32`]: the **FP32 oracle mode** of the device pass. Nothing is rounded, so
//!   the same program agrees with the FP32 host reference
//!   ([`crate::reference::bert::HostEncoder`]) to FP32 noise; a difference there is a logic
//!   error in the program, a difference that appears only at FP16 is rounding (the split WN's
//!   oracle mode made for Whisper, WN plan section 9).
//!
//! It computes nothing new: every operation is a call into an existing reference.

use std::collections::HashMap;
use std::sync::Mutex;

use ot_nn::reference::attn::{LenAttention, masked};
use ot_nn::reference::deberta::{self as nn_deberta, DebertaAttention};
use ot_nn::reference::embed::{EmbedInputs, EmbedShape, embed_ln, sums};
use ot_nn::reference::relbias;
use ot_nn::reference::{head as nn_head, pool as nn_pool};
use ot_whisper::reference::enc::round_f16;

use crate::backend::{EncoderBackend, Output};
use crate::batch::TokenBatch;
use crate::error::EncoderError;
use crate::heads::device::{DenseWeights, tail_weights};
use crate::layout;
use crate::manifest::Manifest;
use crate::program::{Buf, Executor, Gemm, Op, PassInputs, Program, Region};
use crate::reference::Stages;
use crate::reference::ops::{add_inplace, gelu_erf, layer_norm_eps, linear, tanh};
use crate::reference::relative;
use crate::runner::{self, Programs};
use crate::weights::{TensorSource, WeightsError};

/// Where the emulation rounds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Precision {
    /// FP16 storage, as the device.
    Fp16,
    /// No rounding: the FP32 oracle mode.
    Fp32,
}

impl Precision {
    fn round(self, x: f32) -> f32 {
        match self {
            Self::Fp16 => round_f16(x),
            Self::Fp32 => x,
        }
    }

    fn round_all(self, x: &mut [f32]) {
        x.iter_mut().for_each(|v| *v = self.round(*v));
    }
}

/// The host emulation of the device.
#[derive(Debug)]
pub struct Emulator {
    precision: Precision,
    d: usize,
    weights: HashMap<String, Vec<f32>>,
    bufs: HashMap<Buf, Vec<f32>>,
    inputs: Option<PassInputs>,
}

impl Emulator {
    /// Reads every tensor of `src` and the ones derived at load (DeBERTa-v2's relative
    /// projections), rounded to FP16 in [`Precision::Fp16`] except `keep_f32` (the tensors the
    /// device keeps in FP32, [`Program::f32_weights`]).
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub fn new(
        src: &dyn TensorSource,
        precision: Precision,
        keep_f32: &[String],
    ) -> Result<Self, WeightsError> {
        let m: &Manifest = src.manifest();
        let mut weights = HashMap::new();
        let stored = layout::manifest_shapes(m)
            .into_iter()
            .map(|(name, _)| src.tensor_f32(&name).map(|v| (name, v)));
        for item in stored.chain(relative::derived(src)?.into_iter().map(Ok)) {
            let (name, mut values) = item?;
            if !keep_f32.contains(&name) {
                precision.round_all(&mut values);
            }
            weights.insert(name, values);
        }
        Ok(Self {
            precision,
            d: m.dims.hidden_size,
            weights,
            bufs: HashMap::new(),
            inputs: None,
        })
    }

    fn weight(&self, name: &str) -> Result<&[f32], EncoderError> {
        self.weights
            .get(name)
            .map(Vec::as_slice)
            .ok_or_else(|| EncoderError::Device(format!("no tensor `{name}`")))
    }

    fn get(&self, r: Region) -> Result<Vec<f32>, EncoderError> {
        self.bufs
            .get(&r.buf)
            .and_then(|b| b.get(..r.len))
            .map(<[f32]>::to_vec)
            .ok_or_else(|| EncoderError::Device(format!("{r:?} read before it was written")))
    }

    fn put(&mut self, r: Region, values: &[f32]) -> Result<(), EncoderError> {
        if values.len() != r.len {
            return Err(EncoderError::Device(format!(
                "{} values written to {r:?}",
                values.len()
            )));
        }
        let buf = self.bufs.entry(r.buf).or_default();
        if buf.len() < r.len {
            buf.resize(r.len, f32::NAN);
        }
        buf[..r.len].copy_from_slice(values);
        Ok(())
    }

    /// Writes `values` into `r.buf` from element `at` on, leaving the rest of the buffer as is.
    fn put_at(&mut self, r: Region, at: usize, values: &[f32]) -> Result<(), EncoderError> {
        if at + values.len() > r.len {
            return Err(EncoderError::Device(format!(
                "{} values at {at} overrun {r:?}",
                values.len()
            )));
        }
        let buf = self.bufs.entry(r.buf).or_default();
        if buf.len() < r.len {
            buf.resize(r.len, f32::NAN);
        }
        buf[at..at + values.len()].copy_from_slice(values);
        Ok(())
    }

    fn inputs(&self) -> Result<&PassInputs, EncoderError> {
        self.inputs
            .as_ref()
            .ok_or_else(|| EncoderError::Device("no pass inputs uploaded".into()))
    }

    fn gemm(&self, g: &Gemm) -> Result<Vec<f32>, EncoderError> {
        let x = self.get(g.x)?;
        let x = match g.x_stride {
            Some(stride) => (0..g.rows)
                .flat_map(|r| x[r * stride..r * stride + g.inputs].iter().copied())
                .collect(),
            None => x,
        };
        if x.len() != g.rows * g.inputs {
            return Err(EncoderError::Device(format!(
                "{g:?} reads {} values",
                x.len()
            )));
        }
        let b = g.b.as_deref().map(|b| self.weight(b)).transpose()?;
        Ok(linear(&x, g.inputs, self.weight(&g.w)?, b))
    }

    fn embed(&self, out: Region, op: &Op, key_class: usize) -> Result<Vec<f32>, EncoderError> {
        let Op::Embed {
            positions,
            mask_padded,
            pos_offset,
            pad_position,
            eps,
            token_types,
            ..
        } = op
        else {
            return Err(EncoderError::Device("not an embedding".into()));
        };
        let inputs = self.inputs()?;
        let seq = inputs.ids.len() / key_class.max(1);
        let shape = EmbedShape {
            batch: key_class,
            seq,
            d: self.d,
            pos_offset: *pos_offset,
            pad_position: *pad_position,
            eps: *eps,
            mask_padded: *mask_padded,
        };
        let embed = EmbedInputs {
            ids: &inputs.ids,
            lens: &inputs.lens,
            type_ids: inputs.type_ids.as_deref(),
            word: self.weight(layout::EMB_WORD)?,
            pos: if *positions {
                Some(self.weight(layout::EMB_POS)?)
            } else {
                None
            },
            types: if *token_types {
                Some(self.weight(layout::EMB_TYPE)?)
            } else {
                None
            },
            w: self.weight(layout::EMB_LN_W)?,
            b: self.weight(layout::EMB_LN_B)?,
        };
        let values = match self.precision {
            Precision::Fp16 => embed_ln(&embed, shape),
            Precision::Fp32 => sums(&embed, shape)
                .into_iter()
                .enumerate()
                .flat_map(|(r, row)| {
                    let padded = r % seq >= (inputs.lens[r / seq.max(1)] as usize).min(seq);
                    match row {
                        Some(_) if padded && *mask_padded => vec![0.0; self.d],
                        Some(sum) => {
                            layer_norm_eps(&sum, self.d, embed.w, embed.b, f64::from(*eps))
                        }
                        None => vec![f32::NAN; self.d],
                    }
                })
                .collect(),
        };
        if values.len() != out.len {
            return Err(EncoderError::Device(format!(
                "{out:?} for {} values",
                values.len()
            )));
        }
        Ok(values)
    }

    fn step(
        &mut self,
        op: &Op,
        class: usize,
        stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError> {
        let p = self.precision;
        match op {
            Op::Embed { out, .. } => {
                let values = self.embed(*out, op, class)?;
                self.put(*out, &values)?;
            }
            Op::Linear { gemm, relu } => {
                let mut y = self.gemm(gemm)?;
                p.round_all(&mut y);
                if *relu {
                    y.iter_mut().for_each(|v| *v = v.max(0.0));
                }
                self.put(gemm.y, &y)?;
            }
            Op::LinearF32(gemm) | Op::DenseF32(gemm) => {
                let y = self.gemm(gemm)?;
                self.put(gemm.y, &y)?;
            }
            Op::Attention {
                qkv,
                out,
                d,
                head_dim,
                scale,
            } => {
                let lens = self.inputs()?.lens.clone();
                let shape = LenAttention {
                    batch: class,
                    seq: qkv.len / (3 * d * class).max(1),
                    d: *d,
                    head_dim: *head_dim,
                    scale: *scale,
                };
                let mut y = masked(&self.get(*qkv)?, &lens, shape);
                p.round_all(&mut y);
                self.put(*out, &y)?;
            }
            Op::RelBiasAttention { .. } => self.relbias(op, class)?,
            Op::Disentangled { .. } => self.disentangled(op, class)?,
            Op::AddLayerNorm { x, dx, w, b, eps } => {
                let mut sum = self.get(*x)?;
                add_inplace(&mut sum, &self.get(*dx)?);
                p.round_all(&mut sum);
                let mut norm = layer_norm_eps(
                    &sum,
                    self.d,
                    self.weight(w)?,
                    self.weight(b)?,
                    f64::from(*eps),
                );
                p.round_all(&mut norm);
                self.put(*x, &sum)?;
                self.put(*dx, &norm)?;
            }
            Op::Gelu { x } | Op::Tanh { x } => {
                let f = if matches!(op, Op::Gelu { .. }) {
                    gelu_erf
                } else {
                    tanh
                };
                let y: Vec<f32> = self.get(*x)?.into_iter().map(|v| p.round(f(v))).collect();
                self.put(*x, &y)?;
            }
            Op::MeanPool {
                first_only,
                x,
                out,
                seq,
                d,
            } => {
                let mut lens = self.inputs()?.lens.clone();
                if *first_only {
                    lens.fill(1);
                }
                self.put(*out, &nn_pool::mean(&self.get(*x)?, &lens, *seq, *d))?;
            }
            Op::L2Norm { x, d } => {
                let y = nn_pool::l2norm(&self.get(*x)?, *d);
                self.put(*x, &y)?;
            }
            Op::Copy { from, to } => {
                let y = self.get(*from)?;
                self.put(*to, &y)?;
            }
            Op::Sigmoid { x } => {
                let y = nn_head::sigmoid(&self.get(*x)?);
                self.put(*x, &y)?;
            }
            Op::Softmax { x, n } => {
                let y = nn_head::softmax(&self.get(*x)?, *n);
                self.put(*x, &y)?;
            }
            Op::Mark { stage, x } => {
                if let Some(stages) = stages {
                    stages.insert(stage.clone(), self.get(*x)?);
                }
            }
        }
        Ok(())
    }
}

impl Emulator {
    /// MPNet's attention with its relative position bias.
    fn relbias(&mut self, op: &Op, class: usize) -> Result<(), EncoderError> {
        let Op::RelBiasAttention {
            qkv,
            out,
            d,
            head_dim,
            scale,
            table,
        } = op
        else {
            return Err(EncoderError::Device("not a relative-bias attention".into()));
        };
        let lens = self.inputs()?.lens.clone();
        let shape = LenAttention {
            batch: class,
            seq: qkv.len / (3 * d * class).max(1),
            d: *d,
            head_dim: *head_dim,
            scale: *scale,
        };
        let mut y = relbias::attention(&self.get(*qkv)?, &lens, self.weight(table)?, shape);
        self.precision.round_all(&mut y);
        self.put(*out, &y)
    }

    /// One chunk of the disentangled attention: rows `first..first + items` of the pass.
    fn disentangled(&mut self, op: &Op, class: usize) -> Result<(), EncoderError> {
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
        let seq = qkv.len / (3 * d * class).max(1);
        let rows = *first..first + items;
        let lens = self
            .inputs()?
            .lens
            .get(rows.clone())
            .ok_or_else(|| EncoderError::Device(format!("rows {rows:?} of a {class}-row pass")))?
            .to_vec();
        let all = self.get(*qkv)?;
        let part = all
            .get(first * seq * 3 * d..(first + items) * seq * 3 * d)
            .ok_or_else(|| EncoderError::Device(format!("rows {rows:?} past {qkv:?}")))?;
        let names = (
            layout::layer(*layer, layout::part::POS_Q),
            layout::layer(*layer, layout::part::POS_K),
        );
        let shape = DebertaAttention {
            batch: *items,
            seq,
            d: *d,
            head_dim: *head_dim,
            positions: *positions,
        };
        let mut y = nn_deberta::attention(
            part,
            (self.weight(&names.0)?, self.weight(&names.1)?),
            &lens,
            shape,
        );
        self.precision.round_all(&mut y);
        self.put_at(*out, first * seq * d, &y)
    }
}

impl Executor for Emulator {
    fn upload(&mut self, inputs: &PassInputs) -> Result<(), EncoderError> {
        self.inputs = Some(inputs.clone());
        Ok(())
    }

    fn execute(
        &mut self,
        program: &Program,
        mut stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError> {
        for op in &program.ops {
            self.step(op, program.key.class, stages.as_deref_mut())?;
        }
        Ok(())
    }

    fn read(&mut self, region: Region) -> Result<Vec<f32>, EncoderError> {
        self.get(region)
    }
}

/// A model on the [`Emulator`]: the device pass as an [`EncoderBackend`], for the bench and the
/// tests.
#[derive(Debug)]
pub struct EmulatedEncoder {
    manifest: Manifest,
    tail: Vec<DenseWeights>,
    state: Mutex<(Emulator, Programs)>,
}

impl EmulatedEncoder {
    /// Loads `src` at `precision`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] when the model cannot run on the device;
    /// [`EncoderError::Weights`] for a tensor that cannot be read.
    pub fn new(src: &dyn TensorSource, precision: Precision) -> Result<Self, EncoderError> {
        let mut programs = Programs::new(src.manifest())?;
        let emulator = Emulator::new(src, precision, &programs.f32_weights()?)?;
        Ok(Self {
            manifest: src.manifest().clone(),
            tail: tail_weights(src)?,
            state: Mutex::new((emulator, programs)),
        })
    }

    /// The output and the stages of a one-pass batch ([`runner::stages`]).
    ///
    /// # Errors
    ///
    /// As [`runner::stages`].
    pub fn stages(&self, batch: &TokenBatch) -> Result<(Stages, Output), EncoderError> {
        let mut state = self
            .state
            .lock()
            .map_err(|_| EncoderError::Device("a previous pass panicked".into()))?;
        let (emulator, programs) = &mut *state;
        runner::stages(emulator, programs, batch, &self.tail)
    }
}

impl EncoderBackend for EmulatedEncoder {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &TokenBatch) -> Result<Output, EncoderError> {
        let mut state = self
            .state
            .lock()
            .map_err(|_| EncoderError::Device("a previous pass panicked".into()))?;
        let (emulator, programs) = &mut *state;
        runner::run(emulator, programs, batch, &self.tail)
    }
}
