//! FP32 host references (plan section 2.3, `src/reference/`).
//!
//! Every device kernel lands with a host reference here, and its kernel-leg parity test compares
//! the two (plan section 5.0, rule 5).
//!
//! - [`search`]: the decoding reference (LN-C3).
//! - [`ops`]: the operations of the encoder and decoder kernels (LN-C1).
//! - [`model`]: the whole model built from [`ops`], checked against `transformers` (LN-C1).

pub mod model;
pub mod ops;
pub mod search;
