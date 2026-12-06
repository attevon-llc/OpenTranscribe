//! Shared encoder kernels of the native text and audio encoders (plan
//! `docs/design/v080_rust_full_pipeline_plan.md`, sections 3.2 and 3.3).
//!
//! [`kernels`]: [`kernels::NnKernels`], the area enum over the `nn` project's areas
//! (`engine/kernels/ot-nn-kernels`), their build policy and runtime. The model runtime that calls
//! them (`ot-encoder`, lane RF-E1) takes token ids or PCM, never text; this crate knows no model.

pub mod kernels;
