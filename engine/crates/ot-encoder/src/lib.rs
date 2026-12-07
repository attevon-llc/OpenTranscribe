//! The native encoder runtime (`ot-encoder`, lane RF-E1 of v0.8.0's full Rust pipeline).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` sections 3.1 (rows 6-14), 3.3 and 11.3.
//! This crate takes **token ids and lengths**, never text: tokenization is `ot-engine-text`'s
//! (RF-T1), as `ot-whisper` takes ids and leaves the tokenizer to the ASR crate (WN-10).
//!
//! What lives here:
//!
//! - [`config`]: the model families (BERT, RoBERTa/XLM-R, DistilBERT, MPNet, DeBERTa-v2,
//!   wav2vec2), their dimensions and relative attention, read from a Hugging Face `config.json`
//!   (or a GLiNER snapshot's `encoder_config`).
//! - [`audio`]: wav2vec2's front end dimensions and [`audio::AudioBatch`], the unpadded clips an
//!   audio model takes instead of token ids.
//! - [`head`]: what a model computes on top of the encoder: a sequence classifier (toxicity),
//!   a cross-encoder logit (reranker), a sentence-transformers embedding (search) or the hidden
//!   states a head outside this crate reads (GLiNER's DeBERTa backbone).
//! - [`layout`] and [`manifest`]: the exported tensor names and shapes (fused QKV `[3d, d]`, so
//!   the flash kernels read one projection) and `ot-encoder-manifest/v1`, a sha256 per tensor.
//! - [`export`]: a Hugging Face snapshot to that layout, the one exporter.
//! - [`weights`]: the verified loader, and [`weights::TensorSource`], what the reference and the
//!   backends read weights through.
//! - [`batch`]: the input every backend takes, right-padded ids with a length per row.
//! - [`mod@reference`] and [`heads`]: the FP32 host reference of the whole model, built from
//!   `ot_whisper::reference::ops` where the operation is identical. It is the oracle of the
//!   device path (RF-E2) and the starting point of the native CPU backend (RF-E6).
//! - [`parity`]: the per-row cosine embeddings are judged by (element-wise metrics are
//!   `ot_whisper::parity`'s).
//! - [`program`], [`families`], [`heads::device`]: the device pass written once as data, a
//!   [`program::Program`] of kernel launches and products over the shared [`arena`] per pass
//!   shape ([`graph`]: batch class × length bucket), and [`runner`], which cuts a batch into
//!   passes and reassembles the rows. [`pair`] lays out a cross-encoder's query and passage.
//! - [`device`]: the CUDA backend that runs those programs on `ot-nn`'s kernels and cuBLASLt,
//!   one CUDA graph per pass shape (RF-E2); [`emulate`]: the same programs on the host with the
//!   kernels' references, at FP16 or in the FP32 oracle mode (the CPU tests' fake device).
//! - [`span`]: GLiNER's span model on the encoder (its input, output and backend trait); the
//!   host reference is [`reference::gliner`], the CUDA path [`device::span`].
//! - [`backend`]: [`backend::EncoderBackend`] (and [`backend::AudioBackend`] for clips), the one
//!   trait the reference, the CPU backend (RF-E6) and the CUDA backend (RF-E2) implement, so `ot-engine-text` picks a backend by
//!   deployment (GPU image or lite image) without a second code path.
//!
//! Semantics are ported from `transformers` 5.10.4 and `sentence-transformers` 5.7.0 (both
//! Apache-2.0); `NOTICE` names the files. Where a rule is subtle the item's docs cite the file.

// `unsafe` only in `device::exec`, the graph capture (its SAFETY note states the buffer contract).
#![deny(unsafe_code)]

pub mod arena;
pub mod audio;
pub mod backend;
pub mod batch;
pub mod config;
pub mod cpu;
pub mod device;
pub mod emulate;
pub mod error;
pub mod export;
pub mod families;
pub mod graph;
pub mod head;
pub mod heads;
pub mod layout;
pub mod manifest;
pub mod math;
pub mod pair;
pub mod parity;
pub mod program;
pub mod reference;
pub mod runner;
pub mod span;
pub mod weights;

pub use backend::{AudioBackend, EncoderBackend, Output};
pub use batch::TokenBatch;
pub use error::EncoderError;
