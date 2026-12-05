// SPDX-License-Identifier: Apache-2.0
//! Decoder step kernels: embedding, KV write, history-indexed self-attention, group
//! cross-attention, skinny GEMV and position advance (WN plan section 2.4, rows 11-18).
//!
//! Lane LN-B2 writes them on the lane device state of plan section 5.0; this module is the
//! scaffold that keeps the area's files disjoint from the other kernel lanes.
