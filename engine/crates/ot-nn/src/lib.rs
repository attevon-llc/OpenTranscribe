//! Shared encoder kernels of the native text and audio encoders (plan
//! `docs/design/v080_rust_full_pipeline_plan.md`, sections 3.2 and 3.3).
//!
//! - [`kernels`]: [`kernels::NnKernels`], one area enum over the `nn` project's areas
//!   (`engine/kernels/ot-nn-kernels`) **and** the Whisper project's `wenc`, `wgelu` and `wattn`,
//!   whose built PTX it embeds through `ot-whisper` (decision FD-1: one compiled copy). The
//!   Whisper launchers load through it unchanged ([`ot_whisper::kernels::WhisperArea`]).
//! - [`mod@reference`]: the host reference of every new kernel, `f64` inside and rounded where
//!   PyTorch stores a tensor, as `ot_whisper::reference::ops`; checked against PyTorch CPU
//!   outputs dumped by `scripts/encoder_oracle/kernel_refs.py` (`tests/kernel_refs`).
//! - [`kernels::leg`]: the kernel-leg cases (device against host reference, judged with
//!   `tests/kernel_tolerances.toml` through `ot_whisper::parity`), run by the coordinator's E-1
//!   leg through `ot-nn-bench kernels` or `tests/kernels_gpu.rs`.
//!
//! The model runtime that calls these (`ot-encoder`, lane RF-E1) takes token ids or PCM, never
//! text; this crate knows no model.

pub mod kernels;
pub mod reference;
