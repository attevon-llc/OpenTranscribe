// SPDX-License-Identifier: Apache-2.0
//! Prebuilt sm75 tier CUDA kernels (PTX and cubins) of OpenTranscribe's shared encoder runtime.
//!
//! `cargo xtask kernels build --project nn` replaces this file with the generated lookups the
//! first time it builds an area of the project (plan `docs/design/v080_rust_full_pipeline_plan.md`
//! section 3.2); until then the project's areas are source-only and `ot-nn`'s embed module names
//! no file of this crate.

#![no_std]
