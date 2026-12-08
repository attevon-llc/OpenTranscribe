// SPDX-License-Identifier: Apache-2.0
//! The median filter of the alignment heads, width 7 or 3, as CTranslate2's `MedianFilter`
//! (`src/ops/median_filter_cpu.cc`, `median_filter_gpu.cu` at v4.8.4): reflect padding without
//! repeating the edge, and the input passed through when the axis is not longer than the
//! filter's half width. `openai/whisper`'s `timing.median_filter` pads the same way.
//!
//! The median is taken by a fixed sorting network (16 compare-exchanges in 6 layers, the
//! smallest known for seven inputs; Knuth, TAOCP vol. 3, 5.3.4), so every thread runs the same
//! branch-free sequence. `ot-whisper`'s `tests/walign_logic.rs` checks it on all 5,040 orderings
//! of seven distinct values and on ties. Width 3 is a model's own (CrisperWhisper's
//! `median_filter_width`), the median of three by two minima and a maximum.

/// The filter width Whisper uses (`median_filter_width=7`).
pub const WIDTH: usize = 7;

/// Half the width: the filter passes the input through when an axis has at most this many
/// elements.
pub const RANK: usize = WIDTH / 2;

/// The narrow width a model may align with instead (`ot_whisper::manifest::WordTiming`).
pub const NARROW: usize = 3;

/// The compare-exchanges of the network, in order.
const NETWORK: [(usize, usize); 16] = [
    (0, 6),
    (2, 3),
    (4, 5),
    (0, 2),
    (1, 4),
    (3, 6),
    (0, 1),
    (2, 5),
    (3, 4),
    (1, 2),
    (4, 6),
    (2, 3),
    (4, 5),
    (1, 2),
    (3, 4),
    (5, 6),
];

/// The index read for tap `j + offset` of an axis of `depth > RANK` elements, reflected at both
/// ends without repeating the edge.
#[inline(always)]
pub fn reflect(j: usize, offset: isize, depth: usize) -> usize {
    let read = (j as isize + offset).unsigned_abs();
    if read >= depth {
        2 * depth - read - 2
    } else {
        read
    }
}

/// The median of seven values.
#[inline(always)]
#[expect(
    clippy::manual_swap,
    reason = "plain moves of two locals; no slice call in the device's inner loop"
)]
pub fn median7(mut v: [f32; WIDTH]) -> f32 {
    let mut c = 0;
    while c < NETWORK.len() {
        let (a, b) = NETWORK[c];
        if v[a] > v[b] {
            let x = v[a];
            v[a] = v[b];
            v[b] = x;
        }
        c += 1;
    }
    v[RANK]
}

/// The median of three values.
#[inline(always)]
pub fn median3(a: f32, b: f32, c: f32) -> f32 {
    a.min(b).max(a.max(b).min(c))
}
