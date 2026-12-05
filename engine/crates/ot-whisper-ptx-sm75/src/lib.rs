// SPDX-License-Identifier: Apache-2.0
//! Prebuilt sm75 tier CUDA kernels (PTX and cubins) of OpenTranscribe's native Whisper.
//!
//! `cargo xtask kernels build --project whisper` replaces this file with the generated lookups
//! the first time it builds an area of the project (WN plan WN-11); until then the project's
//! areas are source-only and `ot-whisper`'s embed module names no file of this crate.

#![no_std]
