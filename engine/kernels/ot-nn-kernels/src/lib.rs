// SPDX-License-Identifier: Apache-2.0
//! cuda-oxide device kernels of OpenTranscribe's shared encoder runtime (`ot-nn`).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md`, section 3.2 (the `nn` kernel project).
//! Each area is a module behind its own feature, compiled by `cargo xtask kernels build
//! --project nn` into its own PTX module plus exact-architecture cubins. Entry names carry the
//! area prefix, because the host looks kernels up by name; `engine/kernels/manifest.toml` lists
//! every entry, and `cargo xtask kernels check` fails when that list and the `#[kernel]`
//! functions of an area differ.
//!
//! Only what no Whisper area does lives here (decision FD-1): the layer norms, the bias fill,
//! the exact GELU and the uniform-length flash attention are the Whisper project's
//! (`engine/kernels/ot-whisper-kernels`), loaded by `ot-nn` from that project's built PTX.
//!
//! The baseline variant of an area targets `sm_75` with no tier feature; the `sm_80` variant turns
//! on `tier-sm80`. Every variant of an area exports the same kernels with the same parameters.
//!
//! Storage is FP16, arithmetic FP32, rounded once where PyTorch stores a tensor. The host
//! reference of every kernel is in `engine/crates/ot-nn/src/reference/`, its launcher in
//! `src/kernels/`. FP16 tensors travel as `u16` bits. cuda-oxide passes every `&[T]` and
//! `DisjointSlice<T>` parameter as two PTX parameters, a device pointer and a `u64` element
//! count; the host launchers push both.

#![feature(f16)]

pub mod common;

#[cfg(feature = "nattn")]
pub mod nattn;
#[cfg(feature = "nconv")]
pub mod nconv;
#[cfg(feature = "nembed")]
pub mod nembed;
#[cfg(feature = "nf32")]
pub mod nf32;
#[cfg(feature = "nhead")]
pub mod nhead;
#[cfg(feature = "nlstm")]
pub mod nlstm;
#[cfg(feature = "nspan")]
pub mod nspan;
#[cfg(feature = "npool")]
pub mod npool;
