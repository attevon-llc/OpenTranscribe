// SPDX-License-Identifier: Apache-2.0
//! Search kernels: logit rules, greedy choice, log-softmax top-k, beam apply, sampling and token
//! probabilities (WN plan section 2.4, rows 19-24).
//!
//! Lane LN-B4 writes them against `ot_whisper::reference::search`; this module is the scaffold
//! that keeps the area's files disjoint from the other kernel lanes.
