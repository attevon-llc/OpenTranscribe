//! FP32 host references (plan section 3.3, `src/reference/`).
//!
//! - [`ops`]: the operations, reusing `ot_whisper::reference::ops` where identical.
//! - [`bert`]: the whole BERT, RoBERTa/XLM-R, DistilBERT, MPNet and DeBERTa-v2 model with its
//!   head, checked against `transformers` and sentence-transformers layer by layer
//!   (`tests/reference_tiny.rs`, `tests/reference_real.rs`, `tests/relpos_tiny.rs`).
//! - [`gliner`]: GLiNER's span model over the DeBERTa backbone ([`crate::span`]), checked
//!   against gliner's own modules on a tiny model (`tests/relpos_tiny.rs`).
//! - [`relative`]: MPNet's and DeBERTa-v2's relative attention, and DeBERTa-v2's projections of
//!   its relative embeddings, derived once at load.
//! - [`wav2vec2`]: the gender model (wav2vec2 sequence classification) on clips, checked stage by
//!   stage against `transformers` on real audio (`tests/reference_wav2vec2.rs`).
//!
//! The reference is written to be clear, not fast: it is the oracle the device path (RF-E2) is
//! judged against and the starting point of the CPU backend (RF-E6), which replaces its loops
//! with a GEMM crate behind the same [`crate::backend::EncoderBackend`] trait.

pub mod bert;
pub mod gliner;
pub mod ops;
pub mod relative;
pub mod wav2vec2;

use std::collections::BTreeMap;

/// Activations by stage name, `[rows][seq][d]` as `f32`: `emb` and `layer<k>`, the names
/// `scripts/encoder_oracle/tiny_bert.py` writes.
pub type Stages = BTreeMap<String, Vec<f32>>;
