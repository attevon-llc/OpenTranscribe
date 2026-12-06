//! Device passes per model family (plan section 3.3, `src/families/`).
//!
//! - [`bert`]: BERT, RoBERTa/XLM-R and DistilBERT on the `nn` and Whisper kernels.
//! - [`wav2vec2`]: the gender model on the `nn` kernels, the reused Whisper areas and cuBLASLt
//!   products, judged against [`crate::reference::wav2vec2`] (`tests/device_wav2vec2.rs`).
//!
//! The token families write a [`crate::program::Program`] for a manifest and a pass shape; the
//! head's operations come from [`crate::heads::device`]. MPNet and DeBERTa-v2 join here (RF-E3).

pub mod bert;
pub mod wav2vec2;
