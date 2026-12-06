//! [`CudaSpan`]: GLiNER's span model on the GPU, the CUDA [`SpanBackend`].
//!
//! The backbone is a [`CudaEncoder`] (its passes, graphs and the shared arena as for every
//! encoder). After each pass the head runs on the pass's last hidden state `X` where it lies
//! in the arena, never copied to the host ([`crate::span`] states the computation):
//!
//! 1. `nspan_first_subtoken` gathers each word's first sub-token row and each label's
//!    `<<ENT>>` row (FP16, zeros for a word with no sub-token);
//! 2. the BiLSTM (`ot_nn::kernels::lstm::BiLstm`: one input-projection plan, the persistent
//!    recurrence per direction) over the words, each text's word count as its length;
//! 3. `project_start` / `project_end` as FP16 products with the bias filled first and a ReLU
//!    epilogue (the second ReLU is `SpanMarkerV0`'s `cat.relu()`), then the two input halves
//!    of `out_project`'s first layer as FP16 products with FP32 output, once per word;
//! 4. `nspan_markerv0` adds them per span with the FP32 bias and the ReLU (FP16), and
//!    `out_project`'s second layer runs over the spans with FP32 output and bias, in chunks
//!    of texts of at most [`SPAN_CHUNK`] spans so the widest buffer stays bounded;
//! 5. `prompt_rep_layer` over the labels the same way (FP32 out), the scores as one FP32
//!    product per text, `nhead_sigmoid` over them, and one read back.
//!
//! The head runs eagerly after the backbone's graph: its shapes follow each pass's words and
//! labels, and it is about twenty launches. Its buffers are the model's own and grow to the
//! largest pass seen ([`CudaSpan::scratch_bytes`]); they are the head's lease beside the shared
//! arena. Lock order: the head's scratch, then [`CudaEncoder`]'s (the arena first).

mod head;
mod scratch;
mod weights;

use std::sync::{Arc, Mutex, MutexGuard};

use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::lstm::{BiLstm, BiLstmScratch};
use ot_nn::kernels::span::SpanKernels;
use ot_nn::reference::lstm::LstmShape;

use self::scratch::{PassLayout, SpanScratch};
use self::weights::HeadWeights;
use super::backend::CudaEncoder;
use super::exec::Launch;
use super::{EncoderDevice, device_error};
use crate::EncoderBackend;
use crate::error::EncoderError;
use crate::manifest::Manifest;
use crate::program::Precision;
use crate::runner;
use crate::span::{SpanBackend, SpanBatch, SpanScores, span_head};
use crate::weights::TensorSource;

/// Most spans one chunk of the span projections holds: 8,192 spans of `4d` FP16 values
/// (48 MiB at d = 768).
pub const SPAN_CHUNK: usize = 8192;

/// BiLSTM call shapes kept with their scratch (each holds its `[batch · steps, 8H]` gates).
const LSTM_SHAPES: usize = 4;

/// GLiNER's span model on one GPU.
#[derive(Debug)]
pub struct CudaSpan {
    head: HeadWeights,
    kernels: SpanKernels,
    lstm: BiLstm,
    scratch: Mutex<SpanScratch>,
    max_width: usize,
    class_token: u32,
    encoder: CudaEncoder,
}

fn lock<T>(m: &Mutex<T>) -> Result<MutexGuard<'_, T>, EncoderError> {
    m.lock()
        .map_err(|_| EncoderError::Device("a previous span pass panicked".into()))
}

impl CudaSpan {
    /// The backbone as a [`CudaEncoder`] on `device`, then the head's kernels, the BiLSTM and
    /// the head's weights.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Unsupported`] for a model without a span head or one the kernels do not
    /// fit; [`EncoderError::Device`] when the `nspan` or `nlstm` area is not built for this
    /// device or an upload fails; [`EncoderError::Weights`] for a tensor that cannot be read.
    pub fn new(
        device: Arc<EncoderDevice>,
        src: &dyn TensorSource,
        launch: Launch,
    ) -> Result<Self, EncoderError> {
        Self::with_precision(device, src, launch, Precision::Fp16)
    }

    /// [`Self::new`] with the backbone in `precision`: [`Precision::Fp32`] keeps the DeBERTa
    /// backbone's activations and products in FP32 (the head stays FP16, its input rounded once
    /// as it is gathered), which is what holds GLiNER-PII's span probabilities within 2e-3 of
    /// gliner's FP32 model (lane RF-E4); [`Precision::Fp16`] is faster and misses that bound
    /// on a few spans in ten thousand (7 of 18,694 on the five parity sets).
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub fn with_precision(
        device: Arc<EncoderDevice>,
        src: &dyn TensorSource,
        launch: Launch,
        precision: Precision,
    ) -> Result<Self, EncoderError> {
        let (max_width, class_token) = span_head(src.manifest())?;
        let encoder = CudaEncoder::with_precision(Arc::clone(&device), src, launch, precision)?;
        let runtime = &device.runtime;
        let model = Self {
            head: HeadWeights::upload(runtime.stream(), src)?,
            kernels: SpanKernels::load(runtime).map_err(device_error)?,
            lstm: BiLstm::load(runtime).map_err(device_error)?,
            scratch: Mutex::new(SpanScratch::new()),
            max_width,
            class_token,
            encoder,
        };
        runtime.stream().synchronize()?;
        Ok(model)
    }

    /// Device bytes of the head's buffers so far (the backbone's weights are
    /// [`CudaEncoder::weight_bytes`], its activations the shared arena's).
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when a pass panicked holding them.
    pub fn scratch_bytes(&self) -> Result<usize, EncoderError> {
        Ok(lock(&self.scratch)?.bytes())
    }

    /// The backbone.
    #[must_use]
    pub fn encoder(&self) -> &CudaEncoder {
        &self.encoder
    }

    /// The BiLSTM scratch of `shape`, made on first use; the oldest of [`LSTM_SHAPES`] goes.
    fn lstm_scratch<'s>(
        &self,
        cache: &'s mut std::collections::VecDeque<BiLstmScratch>,
        runtime: &NnRuntime,
        shape: LstmShape,
    ) -> Result<&'s mut BiLstmScratch, EncoderError> {
        let at = match cache.iter().position(|s| s.shape() == shape) {
            Some(at) => at,
            None => {
                if cache.len() >= LSTM_SHAPES {
                    cache.pop_front();
                }
                cache.push_back(self.lstm.scratch(runtime, shape).map_err(device_error)?);
                cache.len() - 1
            }
        };
        cache
            .get_mut(at)
            .ok_or_else(|| EncoderError::Device("lstm scratch".into()))
    }
}

impl SpanBackend for CudaSpan {
    fn manifest(&self) -> &Manifest {
        self.encoder.manifest()
    }

    fn scores(&self, batch: &SpanBatch) -> Result<Vec<SpanScores>, EncoderError> {
        let tokens = batch.tokens();
        tokens.check(self.encoder.manifest())?;
        let mut scratch = lock(&self.scratch)?;
        self.encoder.with_exec(|exec, programs, _| {
            let mut out = Vec::with_capacity(tokens.rows());
            for p in runner::plan(tokens)? {
                runner::launch(exec, programs, (tokens, &p), None)?;
                let layout = PassLayout::new(
                    batch,
                    (p.rows.start, p.rows.len(), p.key.bucket),
                    self.class_token,
                )?;
                out.extend(self.head(exec, &mut scratch, &layout, p.key)?);
            }
            Ok(out)
        })
    }
}
