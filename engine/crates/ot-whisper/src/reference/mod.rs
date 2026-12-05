//! FP32 host references (plan section 2.3, `src/reference/`).
//!
//! Every device kernel lands with a host reference here, and its kernel-leg parity test compares
//! the two (plan section 5.0, rule 5).
//!
//! - [`search`]: the decoding reference (LN-C3).
//! - [`ops`]: the operations of the encoder and decoder kernels (LN-C1).
//! - [`model`]: the whole model built from [`ops`], checked against `transformers` (LN-C1).
//! - One file per kernel area, built on [`ops`] with the kernels' FP16 rounding points:
//!   [`enc`] and [`attn`] (LN-B1), [`dec`] (LN-B2), [`mel`] (LN-B3), [`align`] (LN-B4).
//! - [`dec_step`]: a whole decoder step on the lane state, composed from [`dec`] and [`ops`]
//!   (LN-B2), checked against `transformers` in `tests/dec_step.rs`.
//! - [`scale`]: the per-element error scales the accumulating kernels are judged at (K-1).

pub mod align;
pub mod attn;
pub mod dec;
pub mod dec_step;
pub mod enc;
pub mod mel;
pub mod model;
pub mod ops;
pub mod scale;
pub mod search;
