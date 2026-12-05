//! Reading a contention sweep: which batch class still meets the live latency budget (S6).

use serde::Serialize;

/// Live chunk p95 budget from the plan, ms.
pub const LIVE_P95_BUDGET_MS: f64 = 150.0;

/// One cell of a contention sweep.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Cell {
    /// The competing engine's batch class (scheduler max batch, or CT2 `generate` batch).
    pub batch_class: usize,
    /// Live chunk p95 measured while that load ran, ms.
    pub p95_ms: f64,
}

/// The largest batch class whose p95 stays within `budget_ms`; `None` when none does.
#[must_use]
pub fn largest_within_budget(cells: &[Cell], budget_ms: f64) -> Option<usize> {
    cells
        .iter()
        .filter(|c| c.p95_ms <= budget_ms)
        .map(|c| c.batch_class)
        .max()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cell(batch_class: usize, p95_ms: f64) -> Cell {
        Cell {
            batch_class,
            p95_ms,
        }
    }

    #[test]
    fn picks_the_largest_class_inside_the_budget() {
        let cells = [
            cell(4, 80.0),
            cell(8, 120.0),
            cell(16, 149.9),
            cell(32, 210.0),
        ];
        assert_eq!(largest_within_budget(&cells, LIVE_P95_BUDGET_MS), Some(16));
    }

    #[test]
    fn a_class_exactly_on_the_budget_passes_and_none_can_fail_all() {
        assert_eq!(largest_within_budget(&[cell(8, 150.0)], 150.0), Some(8));
        assert_eq!(largest_within_budget(&[cell(4, 151.0)], 150.0), None);
        assert_eq!(largest_within_budget(&[], 150.0), None);
    }

    #[test]
    fn order_of_cells_does_not_matter() {
        let cells = [cell(32, 100.0), cell(4, 90.0)];
        assert_eq!(largest_within_budget(&cells, 150.0), Some(32));
    }
}
