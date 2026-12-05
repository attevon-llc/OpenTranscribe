// SPDX-License-Identifier: Apache-2.0
//! cuda-oxide device kernels of OpenTranscribe's native Whisper runtime (`ot-whisper`).
//!
//! Plan: `docs/design/v080_opt_wn_native_whisper_plan.md`, section 2.4 (the kernel inventory) and
//! WN-11 (the kernels are their own `cudakit_build::Project`, `whisper`, with tier crates
//! `ot-whisper-ptx-sm75` and `-sm80`). Each area is a module behind its own feature, compiled by
//! `cargo xtask kernels build --project whisper` into its own PTX module plus exact-architecture
//! cubins. Entry names carry the area prefix, because the host looks kernels up by name;
//! `engine/kernels/manifest.toml` lists every entry, and `cargo xtask kernels check` fails when
//! that list and the `#[kernel]` functions of an area differ.
//!
//! The baseline variant of an area targets `sm_75` with no tier feature; the `sm_80` variant turns
//! on `tier-sm80`. Every variant of an area exports the same kernels with the same parameters.
//!
//! Storage is FP16, arithmetic FP32. A kernel rounds to FP16 exactly where PyTorch does (linear
//! outputs, GELU, residual adds), as mimizuku does (WN-2); the host reference of every kernel is in
//! `engine/crates/ot-whisper/src/reference/`, and its launcher in `src/kernels/`. FP16 tensors
//! travel as `u16` bits.
//!
//! cuda-oxide passes every `&[T]` and `DisjointSlice<T>` parameter as two PTX parameters, a
//! device pointer and a `u64` element count; the host launchers push both.
//!
//! Ported kernels name their source in their docs; `NOTICE` carries the licences.

#![feature(f16)]

pub mod common;

#[cfg(feature = "walign")]
pub mod walign;
#[cfg(feature = "wattn")]
pub mod wattn;
#[cfg(feature = "wdec")]
pub mod wdec;
#[cfg(feature = "wenc")]
pub mod wenc;
#[cfg(feature = "wgelu")]
pub mod wgelu;
#[cfg(feature = "wmel")]
pub mod wmel;
#[cfg(feature = "wsearch")]
pub mod wsearch;
