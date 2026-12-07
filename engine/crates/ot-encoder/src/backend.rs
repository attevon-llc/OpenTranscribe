//! The one interface every encoder backend implements.
//!
//! Owner answer FD-3 (plan section 10.1): the lite/CPU image runs the encoders on a native CPU
//! backend, not on ONNX Runtime, and the GPU images run them on our kernels. So there are three
//! implementations of one forward pass, and the engine must pick one by deployment, not by code
//! path:
//!
//! | Backend | Lane | Where it runs | Numerics |
//! |---|---|---|---|
//! | [`crate::reference::bert::HostEncoder`] | RF-E1 | tests, the bench, the parity oracle | FP32, `f64` accumulation, clear loops |
//! | the native CPU backend | RF-E6 | the lite image (and any host without a GPU) | FP32 through a pinned GEMM crate and a thread pool |
//! | the CUDA backend | RF-E2 | the GPU images | FP16 weights, FP32 accumulation, `nn` + Whisper kernels, cuBLASLt plans |
//!
//! All three take a [`TokenBatch`] and return an [`Output`] whose shape the manifest's head
//! fixes, so `ot-engine-text` (RF-T1) holds a `Box<dyn EncoderBackend>` per loaded model and the
//! parity harness compares any backend with the reference by calling the same method. A backend
//! is shared across request threads (`Send + Sync`); a device backend that needs a stream per
//! call serialises inside.

use crate::audio::AudioBatch;
use crate::batch::TokenBatch;
use crate::error::EncoderError;
use crate::manifest::Manifest;

/// What a model returns for a batch.
#[derive(Debug, Clone, PartialEq)]
pub enum Output {
    /// A classifier or cross-encoder: `[rows][labels]` logits and the scores after the head's
    /// activation (equal to the logits under `Identity`).
    Scores {
        /// Label names in column order.
        labels: Vec<String>,
        /// Raw logits.
        logits: Vec<f32>,
        /// Activated scores.
        scores: Vec<f32>,
    },
    /// A backbone's hidden states: every valid token of every row, `[Σ len][dim]`, rows in
    /// batch order (the batch's lengths say where each row starts).
    Tokens {
        /// Model width.
        dim: usize,
        /// The hidden states, row-major.
        values: Vec<f32>,
    },
    /// A CTC head's raw logits for every frame of every clip, `[Σ frames][vocab]`, clips in
    /// batch order (`AudioDims::frames` of each clip's length says where each starts).
    Frames {
        /// Vocabulary width.
        vocab: usize,
        /// The logits, row-major.
        logits: Vec<f32>,
    },
    /// A sentence embedding: `[rows][dim]`.
    Embeddings {
        /// Vector width.
        dim: usize,
        /// The vectors, row-major.
        values: Vec<f32>,
    },
}

/// A forward pass of one loaded model.
pub trait EncoderBackend: Send + Sync {
    /// The model's manifest: family, dimensions, head and row limit.
    fn manifest(&self) -> &Manifest;

    /// Runs the model and its head over `batch`.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the batch does not fit the model (ids outside the vocabulary, rows
    /// too long, token types the family does not have) or the backend fails.
    fn run(&self, batch: &TokenBatch) -> Result<Output, EncoderError>;
}

/// A forward pass of one loaded audio model (wav2vec2): clips in, one row of scores per clip
/// (a classifier) or one row of logits per frame (a CTC head).
///
/// The host reference ([`crate::reference::wav2vec2::HostWav2vec2`]) and the CUDA path
/// ([`crate::families::wav2vec2::DeviceWav2vec2`]) implement it, so the diarization runner
/// (RF-G) holds a `Box<dyn AudioBackend>` and the parity harness compares the two by calling the
/// same method.
pub trait AudioBackend: Send + Sync {
    /// The model's manifest: family, dimensions, front end, head and clip limit.
    fn manifest(&self) -> &Manifest;

    /// Runs the model and its head over every clip of `batch`.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when a clip does not fit the model (too short for a frame, longer than
    /// the manifest's limit, not finite) or the backend fails.
    fn run(&self, batch: &AudioBatch) -> Result<Output, EncoderError>;
}
