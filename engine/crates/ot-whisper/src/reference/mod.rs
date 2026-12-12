//! FP32 host references (`src/reference/`).
//!
//! Every device kernel lands with a host reference here, and its kernel-leg parity test compares
//! the two (rule 5).
//!
//! - [`search`]: the decoding reference.
//! - [`ops`]: the operations of the encoder and decoder kernels.
//! - [`model`]: the whole model built from [`ops`], checked against `transformers`.
//! - One file per kernel area, built on [`ops`] with the kernels' FP16 rounding points:
//!   [`enc`] and [`attn`], [`dec`], [`mel`], [`align`].
//! - [`dec_step`]: a whole decoder step on the lane state, composed from [`dec`] and [`ops`],
//!   checked against `transformers` in `tests/dec_step.rs`.
//! - [`scale`]: the per-element error scales the accumulating kernels are judged at (K-1).
//! - [`replay`]: the stepwise alignment replay, the reference of the lane's one-pass alignment.

pub mod align;
pub mod attn;
pub mod dec;
pub mod dec_step;
pub mod enc;
pub mod mel;
pub mod model;
pub mod ops;
pub mod replay;
pub mod scale;
pub mod search;
