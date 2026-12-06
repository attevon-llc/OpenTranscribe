//! The engine's `Text` service glue (v0.8.0 full Rust pipeline plan, sections 3.3 and 3.4).
//!
//! Text classification, reranking, embeddings, span NER, PII detection and sentence splitting
//! behind one contract. The model backends sit behind traits (the device encoders of
//! `ot-encoder`, the CPU spaCy and Presidio ports); this crate owns what every backend shares.

#![forbid(unsafe_code)]
