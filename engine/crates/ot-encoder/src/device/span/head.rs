//! The span head's steps over one pass ([`super`] lists them), and the products they run.

use cudakit::cudarc::driver::{CudaView, CudaViewMut};
use cudakit::{Epilogue, Math, Matmul, Operands, Output, Scale};
use ot_nn::kernels::lstm::BiLstmInputs;
use ot_nn::reference::lstm::LstmShape;
use ot_nn::reference::span::MarkerShape;

use super::scratch::{PassLayout, SpanScratch};
use super::weights::Linear;
use super::{CudaSpan, SPAN_CHUNK};
use crate::EncoderBackend;
use crate::arena::index;
use crate::device::exec::Exec;
use crate::device::{EncoderDevice, addmm_f16};
use crate::error::EncoderError;
use crate::graph::PassKey;
use crate::program::{Buf, Precision};
use crate::span::SpanScores;

/// FP16 operands and output, the FP16 bias filled first (PyTorch's `addmm` order), then a ReLU
/// epilogue when asked.
fn linear_f16(
    device: &EncoderDevice,
    l: &Linear,
    (x, rows, relu): (&CudaView<'_, u16>, usize, bool),
    y: &mut CudaViewMut<'_, u16>,
) -> Result<(), EncoderError> {
    let gpu = device.runtime.gpu();
    let mut spec =
        Matmul::linear(rows, l.outputs, l.inputs, Operands::F16).with_output(Output::F16);
    if relu {
        spec = spec.with_epilogue(Epilogue::Relu);
    }
    let plan = device.plans.plan(gpu, spec)?;
    let bias = l.b_half.as_ref().map(|b| b.as_view());
    addmm_f16(
        (gpu, &device.kernels.glue),
        &plan,
        (x, &l.w.as_view(), bias.as_ref()),
        y,
        l.outputs,
    )
}

/// FP16 operands, FP32 output, the FP32 bias (when the layer has one) in the epilogue.
fn linear_f32(
    device: &EncoderDevice,
    l: &Linear,
    (x, rows): (&CudaView<'_, u16>, usize),
    y: &mut CudaViewMut<'_, f32>,
) -> Result<(), EncoderError> {
    let gpu = device.runtime.gpu();
    let spec = Matmul::linear(rows, l.outputs, l.inputs, Operands::F16);
    match &l.b_float {
        Some(bias) => {
            let plan = device.plans.plan(gpu, spec.with_epilogue(Epilogue::Bias))?;
            gpu.matmul_bias(&plan, Scale::OVERWRITE, x, &l.w, bias, y)?;
        }
        None => {
            let plan = device.plans.plan(gpu, spec)?;
            gpu.matmul(&plan, Scale::OVERWRITE, x, &l.w, y)?;
        }
    }
    Ok(())
}

/// The backbone's last hidden state where the pass left it.
enum Hidden<'a> {
    /// FP16 rows.
    Half(CudaView<'a, u16>),
    /// FP32 rows (the FP32 mode).
    Single(CudaView<'a, f32>),
}

impl CudaSpan {
    /// The head over one pass whose last hidden state is in the arena's `X`.
    pub(super) fn head(
        &self,
        exec: &mut Exec<'_>,
        scratch: &mut SpanScratch,
        layout: &PassLayout,
        key: PassKey,
    ) -> Result<Vec<SpanScores>, EncoderError> {
        let device = exec.device;
        let d = self.encoder.manifest().dims.hidden_size;
        let dims = Dims {
            n: layout.rows,
            w: layout.words,
            c: layout.classes,
            k: self.max_width,
            d,
            wide: 4 * d,
        };
        scratch.size(device.runtime.stream(), layout, dims)?;
        let x_at = index(&Buf::HALF, Buf::X).ok_or_else(|| EncoderError::Device("no X".into()))?;
        let no_x = || EncoderError::Device("no X".into());
        let n = key.tokens() * d;
        let x = match exec.precision {
            Precision::Fp16 => Hidden::Half(exec.arena.half.get(x_at).ok_or_else(no_x)?.slice(..n)),
            Precision::Fp32 => {
                Hidden::Single(exec.arena.single.get(x_at).ok_or_else(no_x)?.slice(..n))
            }
        };
        self.gather_and_recur(device, scratch, &x, dims)?;
        self.markers_and_labels(device, scratch, dims)?;
        self.spans_and_scores(device, scratch, dims)?;
        let stream = device.runtime.stream();
        let total = dims.n * dims.w * dims.k * dims.c;
        device
            .kernels
            .head
            .sigmoid(stream, &mut scratch.scores.get_mut()?.slice_mut(..total))?;
        let probs = stream.clone_dtoh(&scratch.scores.get()?.slice(..total))?;
        stream.synchronize()?;
        Ok(rows_of(&probs, layout, dims.k))
    }

    /// Steps 1 and 2: the word and label rows out of `x` (FP16 rows, or the FP32 mode's rows
    /// rounded to FP16 as they are gathered), the BiLSTM over the words.
    fn gather_and_recur(
        &self,
        device: &EncoderDevice,
        s: &mut SpanScratch,
        x: &Hidden<'_>,
        Dims { n, w, c, d, .. }: Dims,
    ) -> Result<(), EncoderError> {
        let (runtime, stream) = (&device.runtime, device.runtime.stream());
        let word_index = s.word_index.get()?.slice(..n * w);
        let label_index = s.label_index.get()?.slice(..n * c);
        for (index, out) in [
            (&word_index, s.words.get_mut()?.slice_mut(..n * w * d)),
            (&label_index, s.labels.get_mut()?.slice_mut(..n * c * d)),
        ] {
            let mut out = out;
            match x {
                Hidden::Half(x) => self
                    .kernels
                    .first_subtoken(stream, (x, index), &mut out, d)?,
                Hidden::Single(x) => {
                    self.kernels
                        .first_subtoken_f32(stream, (x, index), &mut out, d)?;
                }
            }
        }
        let shape = LstmShape {
            batch: n,
            steps: w,
            input: d,
            hidden: d / 2,
        };
        let lens = s.word_lens.get()?.slice(..n);
        let lstm_scratch = self.lstm_scratch(&mut s.lstm, runtime, shape)?;
        self.lstm.launch(
            runtime,
            BiLstmInputs {
                weights: &self.head.lstm,
                x: &s.words.get()?.slice(..n * w * d),
                lens: &lens,
            },
            lstm_scratch,
            &mut s.lstm_out.get_mut()?.slice_mut(..n * w * d),
        )?;
        Ok(())
    }

    /// Steps 3 and 5a: the start and end markers through their halves of `out_project`'s
    /// first layer; the labels through `prompt_rep_layer`.
    fn markers_and_labels(
        &self,
        device: &EncoderDevice,
        s: &mut SpanScratch,
        Dims {
            n, w, c, d, wide, ..
        }: Dims,
    ) -> Result<(), EncoderError> {
        let words = n * w;
        for (side, layers) in [&self.head.start, &self.head.end].into_iter().enumerate() {
            let h = s.lstm_out.get()?.slice(..words * d);
            let mut mid = s.wide.get_mut()?.slice_mut(..words * wide);
            linear_f16(device, &layers[0], (&h, words, true), &mut mid)?;
            let mid = s.wide.get()?.slice(..words * wide);
            let mut rep = s.reps.get_mut()?.slice_mut(..words * d);
            linear_f16(device, &layers[1], (&mid, words, true), &mut rep)?;
            let rep = s.reps.get()?.slice(..words * d);
            let half = s
                .halves
                .get_mut(side)
                .ok_or_else(|| EncoderError::Device("no half buffer".into()))?;
            let mut out = half.get_mut()?.slice_mut(..words * wide);
            linear_f32(device, &self.head.out_halves[side], (&rep, words), &mut out)?;
        }
        let labels = s.labels.get()?.slice(..n * c * d);
        let mut mid = s.wide.get_mut()?.slice_mut(..n * c * wide);
        linear_f16(
            device,
            &self.head.prompt[0],
            (&labels, n * c, true),
            &mut mid,
        )?;
        let mid = s.wide.get()?.slice(..n * c * wide);
        let mut out = s.label_reps.get_mut()?.slice_mut(..n * c * d);
        linear_f32(device, &self.head.prompt[1], (&mid, n * c), &mut out)
    }

    /// Steps 4 and 5b: the spans in chunks of texts, then each text's scores.
    fn spans_and_scores(
        &self,
        device: &EncoderDevice,
        s: &mut SpanScratch,
        dims: Dims,
    ) -> Result<(), EncoderError> {
        let Dims {
            n,
            w,
            c,
            k,
            d,
            wide,
        } = dims;
        let (gpu, stream) = (device.runtime.gpu(), device.runtime.stream());
        let score_plan = device
            .plans
            .plan(gpu, Matmul::linear(w * k, c, d, Operands::F32(Math::Fp32)))?;
        let group = dims.group();
        let [a, b] = &s.halves;
        for first in (0..n).step_by(group) {
            let g = group.min(n - first);
            let rows = first * w * wide..(first + g) * w * wide;
            let marker = MarkerShape {
                rows: g,
                words: w,
                max_width: k,
                wide,
            };
            self.kernels.markerv0(
                stream,
                (
                    &a.get()?.slice(rows.clone()),
                    &b.get()?.slice(rows),
                    &self.head.out_bias.as_view(),
                    &s.word_lens.get()?.slice(first..first + g),
                ),
                &mut s.span_hidden.get_mut()?.slice_mut(..g * w * k * wide),
                marker,
            )?;
            let hidden = s.span_hidden.get()?.slice(..g * w * k * wide);
            let mut reps = s.span_reps.get_mut()?.slice_mut(..g * w * k * d);
            linear_f32(device, &self.head.out, (&hidden, g * w * k), &mut reps)?;
            for r in 0..g {
                let reps = s.span_reps.get()?.slice(r * w * k * d..(r + 1) * w * k * d);
                let t = first + r;
                let labels = s.label_reps.get()?.slice(t * c * d..(t + 1) * c * d);
                let mut out = s
                    .scores
                    .get_mut()?
                    .slice_mut(t * w * k * c..(t + 1) * w * k * c);
                gpu.matmul(&score_plan, Scale::OVERWRITE, &reps, &labels, &mut out)?;
            }
        }
        Ok(())
    }
}

/// The shape of one pass's head.
#[derive(Debug, Clone, Copy)]
pub(super) struct Dims {
    /// Texts.
    pub(super) n: usize,
    /// Word slots per text.
    pub(super) w: usize,
    /// Label slots per text.
    pub(super) c: usize,
    /// Span widths.
    pub(super) k: usize,
    /// Model width.
    pub(super) d: usize,
    /// `out_project`'s inner width, `4d`.
    pub(super) wide: usize,
}

impl Dims {
    /// Texts per chunk of the span projections: as many as [`SPAN_CHUNK`] spans hold, at least
    /// one.
    pub(super) fn group(self) -> usize {
        (SPAN_CHUNK / (self.w * self.k).max(1)).clamp(1, self.n.max(1))
    }
}

/// Each text's `[words][max_width][classes]` probabilities out of the pass's padded
/// `[texts][slots][max_width][label slots]`; spans past the text are 0.
fn rows_of(probs: &[f32], layout: &PassLayout, k: usize) -> Vec<SpanScores> {
    let (w, c) = (layout.words, layout.classes);
    layout
        .word_lens
        .iter()
        .zip(&layout.row_classes)
        .enumerate()
        .map(|(r, (&words, &classes))| {
            let words = words as usize;
            let mut out = vec![0.0f32; words * k * classes];
            for s in 0..words {
                for width in 0..k.min(words - s) {
                    let from = ((r * w + s) * k + width) * c;
                    let to = (s * k + width) * classes;
                    if let (Some(src), Some(dst)) = (
                        probs.get(from..from + classes),
                        out.get_mut(to..to + classes),
                    ) {
                        dst.copy_from_slice(src);
                    }
                }
            }
            SpanScores {
                words,
                max_width: k,
                classes,
                probs: out,
            }
        })
        .collect()
}
