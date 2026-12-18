//! What a decoded window's alignment takes, and how a device lays the alignment passes out.
//!
//! A window that asks for alignment is aligned on its best hypothesis's teacher-forced
//! sequence, CTranslate2's `align` input. The lane runs that sequence as **one pass** of rows,
//! row `p` feeding position `p` and attending to positions `0..=p`, instead of one decode step
//! per position ([`super::LaneDevice::align`]); the stepwise teacher-forced run is the host reference
//! ([`crate::reference::replay`]).
//!
//! `plan_passes` and `live_chunks` are the CUDA lane's layout of a pass: each window takes a
//! block of `block` rows (its positions, then idle rows), so a row's earlier positions sit at
//! fixed rows of its block, and the rows run in chunks no larger than the decoder's scratch.

use std::ops::Range;

use super::LaneError;
use super::admit::{AlignRequest, LaneRules};
use super::state::LaneShape;
use crate::align::AlignMatrix;
use crate::reference::align::AlignItem;
use crate::reference::search::WindowResult;

/// What a decoded window's alignment takes.
pub(super) enum Plan {
    /// A pass over `sequence`, post-processed as `item`.
    Pass { sequence: Vec<u32>, item: AlignItem },
    /// Nothing to align: no text, no encoder frames (fewer than two mel frames, CTranslate2
    /// 4.8.1 and later), or no position left for the sequence. The matrix is empty.
    Empty(AlignMatrix),
}

/// The alignment of `result`'s best hypothesis: `start_sequence`, `<|notimestamps|>`, its text
/// tokens (ids below `<|endoftext|>`) and `<|endoftext|>`, CTranslate2's `align` input
/// (`src/models/whisper.cc:449-461` at v4.8.4). `None` without a hypothesis.
pub(super) fn plan_of(
    result: &WindowResult,
    request: &AlignRequest,
    rules: &LaneRules,
    shape: &LaneShape,
) -> Option<Plan> {
    let special = rules.special;
    let text: Vec<u32> = result
        .hypotheses
        .first()?
        .tokens
        .iter()
        .copied()
        .filter(|t| *t < special.eot)
        .collect();
    let frames = (request.num_frames / 2).min(shape.frames);
    // A hypothesis that filled every position has no room for `<|endoftext|>`: it is not
    // aligned, as CTranslate2 cannot embed a position past the model's.
    let fits = request.start_sequence.len() + text.len() + 2 <= shape.positions;
    if text.is_empty() || frames == 0 || !fits {
        return Some(Plan::Empty(AlignMatrix {
            rows: text.len() + 1,
            frames: 0,
            values: Vec::new(),
            text_token_probs: Vec::new(),
        }));
    }
    let mut sequence = request.start_sequence.clone();
    sequence.push(special.no_timestamps);
    sequence.extend(&text);
    sequence.push(special.eot);
    let item = AlignItem {
        tokens: sequence.len(),
        first: request.start_sequence.len(),
        frames,
    };
    Some(Plan::Pass { sequence, item })
}

/// Why a window's alignment request does not fit the lane, if it does not.
pub(super) fn check_align(request: &AlignRequest, shape: &LaneShape) -> Option<LaneError> {
    if !shape.aligns() {
        return Some(LaneError::Fit(
            "the window asks for alignment and the lane captures no alignment heads".into(),
        ));
    }
    // The longest sequence: start sequence, `<|notimestamps|>`, every position the decode may
    // fill, `<|endoftext|>`; the decode's own fit check bounds the text by the positions.
    if request.start_sequence.len() + 2 > shape.positions {
        return Some(LaneError::Fit(format!(
            "a start sequence of {} tokens for rows of {}",
            request.start_sequence.len(),
            shape.positions
        )));
    }
    None
}

/// The rows a device runs alignment passes in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct PassGeometry {
    /// Rows one pass lays out: its pass buffers' capacity.
    pub capacity: usize,
    /// Rows that share one read of a window's cross K/V: a block and a chunk start on a
    /// multiple of it, so one window's rows never share a group with another's.
    pub quantum: usize,
    /// Most rows run at once: the decoder scratch's rows, rounded down to the quantum.
    pub chunk: usize,
}

impl PassGeometry {
    /// Passes of up to `capacity` rows, run on a decoder scratch of `scratch_rows` rows whose
    /// cross-attention groups hold up to `max_width` rows: the quantum is the largest power of
    /// two at most both.
    #[must_use]
    pub(crate) fn new(capacity: usize, scratch_rows: usize, max_width: usize) -> Self {
        let most = scratch_rows.min(max_width).max(1);
        let quantum = 1usize << most.ilog2();
        Self {
            capacity,
            quantum,
            chunk: (scratch_rows / quantum * quantum).max(quantum),
        }
    }
}

/// One alignment pass: windows `windows` of the list planned, each in a block of `block` rows.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct PassPlan {
    /// The windows, as a range of the planned list.
    pub windows: Range<usize>,
    /// Rows per window: the longest sequence of the pass, rounded up to the quantum.
    pub block: usize,
}

impl PassPlan {
    /// Rows the pass lays out.
    #[must_use]
    pub(crate) fn rows(&self) -> usize {
        self.windows.len() * self.block
    }
}

/// The passes that align windows of `tokens` sequence lengths, in order: each pass takes the
/// next windows while their blocks fit `geometry.capacity`.
///
/// # Errors
///
/// [`LaneError::Fit`] for an empty sequence, or one whose block alone exceeds the capacity.
pub(crate) fn plan_passes(
    tokens: &[usize],
    geometry: PassGeometry,
) -> Result<Vec<PassPlan>, LaneError> {
    let block_of = |n: usize| n.next_multiple_of(geometry.quantum);
    let mut passes: Vec<PassPlan> = Vec::new();
    for (i, &n) in tokens.iter().enumerate() {
        if n == 0 || block_of(n) > geometry.capacity {
            return Err(LaneError::Fit(format!(
                "an alignment of {n} tokens for passes of {} rows",
                geometry.capacity
            )));
        }
        if let Some(last) = passes.last_mut() {
            let block = last.block.max(block_of(n));
            if (last.windows.len() + 1) * block <= geometry.capacity {
                last.block = block;
                last.windows.end = i + 1;
                continue;
            }
        }
        passes.push(PassPlan {
            windows: i..i + 1,
            block: block_of(n),
        });
    }
    Ok(passes)
}

/// The row ranges a pass of windows of `tokens` lengths in blocks of `block` rows runs, in
/// order: chunks of at most `geometry.chunk` rows, each trimmed to its live rows (row `w ·
/// block + p` is live when `p < tokens[w]`) rounded out to the quantum; chunks without a live
/// row are left out. Every live row's earlier positions are in its chunk or an earlier one.
#[must_use]
pub(crate) fn live_chunks(
    tokens: &[usize],
    block: usize,
    geometry: PassGeometry,
) -> Vec<Range<usize>> {
    let live = |row: usize| tokens.get(row / block).is_some_and(|n| row % block < *n);
    let rows = tokens.len() * block;
    let q = geometry.quantum;
    (0..rows)
        .step_by(geometry.chunk)
        .filter_map(|start| {
            let end = (start + geometry.chunk).min(rows);
            let first = (start..end).find(|r| live(*r))?;
            let last = (start..end).rev().find(|r| live(*r))?;
            Some(first / q * q..((last + 1).next_multiple_of(q)).min(end))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::{PassGeometry, PassPlan, live_chunks, plan_passes};
    use crate::lane::LaneError;

    #[test]
    fn the_quantum_is_the_widest_power_of_two_the_scratch_and_the_kernel_allow() {
        assert_eq!(
            PassGeometry::new(448, 40, 8),
            PassGeometry {
                capacity: 448,
                quantum: 8,
                chunk: 40
            }
        );
        assert_eq!(PassGeometry::new(448, 5, 8).quantum, 4);
        assert_eq!(PassGeometry::new(448, 5, 8).chunk, 4);
        assert_eq!(PassGeometry::new(448, 1, 8).quantum, 1);
        assert_eq!(PassGeometry::new(448, 1, 8).chunk, 1);
        assert_eq!(PassGeometry::new(448, 160, 8).chunk, 160);
        assert_eq!(PassGeometry::new(448, 43, 8).chunk, 40);
    }

    #[test]
    fn windows_share_a_pass_while_their_blocks_fit() {
        let g = PassGeometry::new(448, 40, 8);
        let passes = plan_passes(&[100, 30, 101, 60, 448], g).unwrap_or_default();
        // 100, 30, 101 and 60 in blocks of 104 (416 rows); 448 alone.
        assert_eq!(
            passes,
            [
                PassPlan {
                    windows: 0..4,
                    block: 104
                },
                PassPlan {
                    windows: 4..5,
                    block: 448
                }
            ]
        );
        assert_eq!(passes[0].rows(), 416);
        // A longer window that would push the pass past its capacity starts the next one.
        let passes = plan_passes(&[100, 100, 100, 120], g).unwrap_or_default();
        assert_eq!(passes.len(), 2);
        assert_eq!(passes[0].windows, 0..3);
        assert_eq!(passes[1].block, 120);
    }

    #[test]
    fn a_window_that_cannot_fit_any_pass_is_refused() {
        let g = PassGeometry::new(448, 40, 8);
        assert!(matches!(plan_passes(&[449], g), Err(LaneError::Fit(_))));
        assert!(matches!(plan_passes(&[3, 0], g), Err(LaneError::Fit(_))));
        assert_eq!(plan_passes(&[], g).unwrap_or_default(), []);
    }

    #[test]
    fn chunks_cover_every_live_row_in_order_and_skip_idle_blocks() {
        let g = PassGeometry::new(448, 40, 8);
        // Two windows of 10 and 50 positions in blocks of 56.
        let chunks = live_chunks(&[10, 50], 56, g);
        assert_eq!(chunks, [0..16, 56..80, 80..112]);
        let covered: Vec<usize> = chunks.iter().flat_map(Clone::clone).collect();
        for w in 0..2 {
            for p in 0..[10, 50][w] {
                assert!(covered.contains(&(w * 56 + p)), "row ({w}, {p}) missing");
            }
        }
        assert!(
            covered.windows(2).all(|r| r[0] < r[1]),
            "in order, once each"
        );
        for c in &chunks {
            assert!(c.len() <= g.chunk && c.start % g.quantum == 0 && c.end % g.quantum == 0);
        }
    }

    #[test]
    fn a_one_row_scratch_runs_one_position_per_chunk() {
        let g = PassGeometry::new(448, 1, 8);
        assert_eq!(live_chunks(&[3], 3, g), [0..1, 1..2, 2..3]);
    }
}
