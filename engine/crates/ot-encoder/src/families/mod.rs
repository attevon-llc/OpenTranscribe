//! Device forward passes per model family (plan section 3.3, `src/families/`).
//!
//! - [`wav2vec2`]: the gender model on the `nn` kernels, the reused Whisper areas and cuBLASLt
//!   products, judged against [`crate::reference::wav2vec2`] (`tests/device_wav2vec2.rs`).

pub mod wav2vec2;
