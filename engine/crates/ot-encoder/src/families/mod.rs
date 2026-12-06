//! Device passes per model family (plan section 3.3, `src/families/`).
//!
//! - [`bert`]: BERT, RoBERTa/XLM-R and DistilBERT on the `nn` and Whisper kernels.
//!
//! Each family writes a [`crate::program::Program`] for a manifest and a pass shape; the head's
//! operations come from [`crate::heads::device`]. MPNet, DeBERTa-v2 and wav2vec2 join here
//! (RF-E3, RF-E5).

pub mod bert;
