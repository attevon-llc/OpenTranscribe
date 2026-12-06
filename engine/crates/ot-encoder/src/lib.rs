//! The native encoder runtime (`ot-encoder`, lane RF-E1 of v0.8.0's full Rust pipeline).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` sections 3.1 (rows 6-14), 3.3 and 11.3.
//! This crate takes **token ids and lengths**, never text: tokenization is `ot-engine-text`'s
//! (RF-T1), as `ot-whisper` takes ids and leaves the tokenizer to the ASR crate (WN-10).
//!
//! What lives here:
//!
//! - [`config`]: the model families (BERT, RoBERTa/XLM-R, DistilBERT) and their dimensions,
//!   read from a Hugging Face `config.json`.
//! - [`head`]: what a model computes on top of the encoder: a sequence classifier (toxicity),
//!   a cross-encoder logit (reranker) or a sentence-transformers embedding (search).
//! - [`layout`] and [`manifest`]: the exported tensor names and shapes (fused QKV `[3d, d]`, so
//!   the flash kernels read one projection) and `ot-encoder-manifest/v1`, a sha256 per tensor.
//! - [`export`]: a Hugging Face snapshot to that layout, the one exporter.
//! - [`weights`]: the verified loader, and [`weights::TensorSource`], what the reference and the
//!   backends read weights through.
//!
//! Semantics are ported from `transformers` 5.10.4 and `sentence-transformers` 5.7.0 (both
//! Apache-2.0); `NOTICE` names the files. Where a rule is subtle the item's docs cite the file.

#![forbid(unsafe_code)]

pub mod config;
pub mod export;
pub mod head;
pub mod layout;
pub mod manifest;
pub mod weights;
