// SPDX-License-Identifier: Apache-2.0
//! Device log-mel: framing, power and mel, range and padding (WN plan section 2.4, rows 26-28).
//!
//! Lane LN-B3 writes them; this module is the scaffold that keeps the area's files disjoint from
//! the other kernel lanes.
