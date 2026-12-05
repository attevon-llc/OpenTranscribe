// SPDX-License-Identifier: Apache-2.0
//! The decisions of the search kernels as plain functions over plain values: no thread index, no
//! shared memory, no device intrinsic. The kernels call them; `ot-whisper`'s
//! `tests/wsearch_logic.rs` includes the same files and checks them against the host reference,
//! `ot_whisper::reference::search` (LN-C3), on its CTranslate2 goldens, so the logic a kernel
//! runs is tested on a CPU before any kernel leg.
//!
//! Each file names only its siblings (`super::…`), so it compiles unchanged in both crates.

pub mod beam;
pub mod philox;
pub mod rank;
pub mod rules;
