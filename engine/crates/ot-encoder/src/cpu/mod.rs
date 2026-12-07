//! The native CPU backend (lane RF-E6, owner answer FD-3): the encoders on the lite image and on
//! every host without a card, with no ONNX Runtime and no Python.
//!
//! It is the host reference's forward pass ([`crate::reference`]) on [`crate::math::Math::Cpu`]:
//! `f32` products on `ot-cpu`'s GEMM (BLIS-style packing, FMA/AVX2 on x86-64 and NEON on
//! aarch64, chosen at run time) with the rows split across one thread pool, attention as two
//! products per head, and the row-wise operations (layer norm, GELU) across the same threads.
//! There is one implementation of each model's structure, so the oracle and the backend cannot
//! drift apart; they differ only in the arithmetic, and `tests/cpu_parity.rs` holds the
//! backend to the same `transformers` goldens as the oracle.
//!
//! The pool is sized by the caller from the `[cpu]` budget (`cpu.<profile>.cores_share`,
//! `text.cpu_threads`) and is shared by every model built from the same [`Cpu`], so concurrent
//! calls never take more cores than the operator gave the engine.
//!
//! Numerics: weights and activations are `f32`; a product accumulates in `f32` (the
//! micro-kernel's FMAs) where the oracle accumulates in `f64`, so the two agree to FP32 noise
//! (relative L2 under 1e-6 per layer on the goldens), the same bar `transformers` meets against
//! itself across BLAS builds. Softmax, layer norm and GELU run the oracle's `f64` functions.

mod attention;
mod conv;

use std::sync::Arc;

use ot_cpu::Compute;

use crate::error::EncoderError;
use crate::math::Math;
use crate::reference::bert::HostEncoder;
use crate::reference::gliner::HostSpan;
use crate::reference::wav2vec2::HostWav2vec2;
use crate::weights::{TensorSource, WeightsError};

/// A CPU backend: the thread pool every model built from it computes on.
#[derive(Debug, Clone)]
pub struct Cpu {
    compute: Arc<Compute>,
}

impl Cpu {
    /// A backend over `compute`.
    #[must_use]
    pub fn new(compute: Arc<Compute>) -> Self {
        Self { compute }
    }

    /// A backend over a new pool of `threads` threads.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Cpu`] when the pool cannot start.
    pub fn with_threads(threads: usize) -> Result<Self, EncoderError> {
        Ok(Self::new(Arc::new(Compute::new(threads)?)))
    }

    /// The pool and products.
    pub(crate) fn compute(&self) -> &Compute {
        &self.compute
    }

    /// The pool's size.
    #[must_use]
    pub fn threads(&self) -> usize {
        self.compute.threads()
    }

    /// A token model (BERT, RoBERTa/XLM-R, DistilBERT, MPNet, DeBERTa-v2) of `src` on this
    /// backend; it is an [`crate::EncoderBackend`].
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub fn encoder(&self, src: &dyn TensorSource) -> Result<HostEncoder, WeightsError> {
        HostEncoder::with_math(src, Math::Cpu(self.clone()))
    }

    /// The wav2vec2 classifier of `src` on this backend; it is an [`crate::AudioBackend`].
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a model that is not a wav2vec2 classifier or a tensor that cannot
    /// be read.
    pub fn audio(&self, src: &dyn TensorSource) -> Result<HostWav2vec2, WeightsError> {
        HostWav2vec2::with_math(src, Math::Cpu(self.clone()))
    }

    /// GLiNER's span model of `src` on this backend; it is a [`crate::span::SpanBackend`].
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read, or a manifest without a span head.
    pub fn span(&self, src: &dyn TensorSource) -> Result<HostSpan, WeightsError> {
        HostSpan::with_math(src, Math::Cpu(self.clone()))
    }
}
