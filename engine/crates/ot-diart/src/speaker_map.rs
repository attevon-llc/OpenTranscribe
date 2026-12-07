//! `diart.mapping.SpeakerMap` for the minimisation objective, the only one the clustering uses.
//!
//! A map is a cost matrix (local speakers x global centres) in which [`INVALID`] marks a masked
//! pair. Its assignment is the optimal one over the whole matrix; a row counts as mapped when it
//! has any unmasked cell, which is diart's `valid_assignments(strict=False)`. The solver is
//! `pathfinding`'s Hungarian algorithm on integer costs: scipy's `linear_sum_assignment` takes
//! floats and a 1e10 sentinel, and the integer sentinel below dominates every sum of real costs
//! the same way. Real costs are cosine distances, so they sit in `0..=2` and are scaled by 1e12.

use pathfinding::prelude::{Matrix, kuhn_munkres_min};

use crate::DiartError;

/// diart's sentinel for a masked pair (`MinimizationObjective.invalid_value`).
pub(crate) const INVALID: f64 = 1e10;
/// Fixed-point factor for real costs.
const SCALE: f64 = 1e12;
/// The masked pair in fixed point: above the sum of one real cost per row (<= 2e12 each, so
/// 500 local speakers still fit) and far below `i64::MAX` for the solver's label arithmetic.
const INVALID_SCALED: i64 = 1_000_000_000_000_000;

#[derive(Debug, Clone)]
pub(crate) struct SpeakerMap {
    rows: usize,
    cols: usize,
    cost: Vec<f64>,
}

fn scaled(cost: f64) -> i64 {
    // `!(cost < INVALID)` also catches NaN, which `as i64` would turn into a free cell.
    if cost < INVALID {
        (cost * SCALE).round() as i64
    } else {
        INVALID_SCALED
    }
}

impl SpeakerMap {
    /// A map over the given row-major costs.
    pub(crate) fn from_costs(rows: usize, cols: usize, cost: Vec<f64>) -> Self {
        debug_assert_eq!(cost.len(), rows * cols);
        Self { rows, cols, cost }
    }

    /// `SpeakerMapBuilder.hard_map`: 0 on the given pairs, masked everywhere else.
    pub(crate) fn hard(rows: usize, cols: usize, assignments: &[(usize, usize)]) -> Self {
        let mut map = Self::from_costs(rows, cols, vec![INVALID; rows * cols]);
        for &(src, tgt) in assignments {
            map.cost[src * cols + tgt] = 0.0;
        }
        map
    }

    /// One row of costs.
    pub(crate) fn row(&self, src: usize) -> &[f64] {
        self.cost
            .chunks_exact(self.cols.max(1))
            .nth(src)
            .unwrap_or_default()
    }

    /// `is_source_speaker_mapped`: the row has a cell that is not masked.
    pub(crate) fn is_source_mapped(&self, src: usize) -> bool {
        self.row(src).iter().copied().fold(f64::INFINITY, f64::min) != INVALID
    }

    /// The optimal assignment of every row to a column.
    fn solve(&self) -> Result<Vec<usize>, DiartError> {
        if self.rows == 0 {
            return Ok(Vec::new());
        }
        let err = |reason: String| DiartError::Assignment {
            rows: self.rows,
            cols: self.cols,
            reason,
        };
        if self.rows > self.cols {
            return Err(err("more rows than columns".to_owned()));
        }
        let weights = Matrix::from_vec(
            self.rows,
            self.cols,
            self.cost.iter().map(|&c| scaled(c)).collect(),
        )
        .map_err(|e| err(e.to_string()))?;
        Ok(kuhn_munkres_min(&weights).1)
    }

    /// `valid_assignments()`: (local, global) for every mapped row, in row order.
    pub(crate) fn valid_assignments(&self) -> Result<Vec<(usize, usize)>, DiartError> {
        let targets = self.solve()?;
        Ok(targets
            .into_iter()
            .enumerate()
            .filter(|&(src, _)| self.is_source_mapped(src))
            .collect())
    }

    /// `set_source_speaker`: a free pair `src -> tgt`.
    pub(crate) fn set_source_speaker(&self, src: usize, tgt: usize) -> Self {
        let mut map = self.clone();
        map.cost[src * self.cols + tgt] = 0.0;
        map
    }

    /// `unmap_speakers`: masks whole rows and whole columns.
    pub(crate) fn unmap_speakers(&self, sources: &[usize], targets: &[usize]) -> Self {
        let mut map = self.clone();
        for &src in sources {
            map.cost[src * self.cols..(src + 1) * self.cols].fill(INVALID);
        }
        for &tgt in targets {
            for src in 0..self.rows {
                map.cost[src * self.cols + tgt] = INVALID;
            }
        }
        map
    }

    /// `unmap_threshold`: masks every row whose assigned pair costs `threshold` or more. The
    /// whole row goes, not just the pair, so the speaker is "unidentified" even when another
    /// centre is close.
    pub(crate) fn unmap_threshold(&self, threshold: f64) -> Result<Self, DiartError> {
        let too_far: Vec<usize> = self
            .valid_assignments()?
            .into_iter()
            .filter(|&(src, tgt)| self.row(src).get(tgt).is_some_and(|&c| c >= threshold))
            .map(|(src, _)| src)
            .collect();
        Ok(self.unmap_speakers(&too_far, &[]))
    }
}
