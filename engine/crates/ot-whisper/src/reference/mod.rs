//! FP32 host references (plan section 2.3, `src/reference/`).
//!
//! Every device kernel lands with a host reference here, and its kernel-leg parity test compares
//! the two (plan section 5.0, rule 5). [`search`] is the decoding reference (LN-C3).

pub mod search;
