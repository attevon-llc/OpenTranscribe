//! What a tuning run found, in the shape the reports and the tests read.

use ot_engine_config::EngineConfig;
use serde::Serialize;

use super::cell::{Cell, CellRecord};
use super::constraints::{Constraints, Violation};

/// A cell as the report shows it.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub(crate) struct Measured {
    /// sha256 of the candidate's effective configuration.
    pub config_sha256: String,
    /// Mean throughput, audio seconds per second.
    pub throughput: f64,
    /// Range of the runs' throughputs.
    pub spread: f64,
    /// Highest NVML peak, MB.
    pub vram_peak_mb: u64,
    /// Constraints it broke; empty when feasible.
    pub violations: Vec<Violation>,
    /// Whether the measurements came from the cache.
    pub cached: bool,
}

impl Measured {
    /// Judge a cell.
    #[must_use]
    pub(crate) fn of(cell: &Cell, constraints: &Constraints, vram_budget_mb: u64) -> Self {
        let r: &CellRecord = &cell.record;
        Self {
            config_sha256: r.config_sha256.clone(),
            throughput: r.throughput(),
            spread: r.spread(),
            vram_peak_mb: r.vram_peak_mb(),
            violations: r.violations(constraints, vram_budget_mb),
            cached: cell.cached,
        }
    }

    /// Whether every constraint held in every run.
    #[must_use]
    pub(crate) fn feasible(&self) -> bool {
        self.violations.is_empty()
    }
}

/// What became of a candidate.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "fate", rename_all = "snake_case")]
pub(crate) enum Fate {
    /// The starting configuration.
    Start,
    /// Became the incumbent.
    Adopted,
    /// Feasible, but not better than the incumbent by more than twice the run-to-run spread.
    NotBetter,
    /// Broke a constraint.
    Infeasible,
    /// The loader refuses it, so it was not run.
    Skipped {
        /// The loader's findings.
        reason: String,
    },
}

/// One row of the search trace.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub(crate) struct TraceRow {
    /// Pass over the knobs, from 1 (0 for the start).
    pub pass: u32,
    /// The knob.
    pub knob: String,
    /// The value tried, as text.
    pub setting: String,
    /// What became of it.
    pub fate: Fate,
    /// Its measurements; absent for a skipped candidate.
    pub measured: Option<Measured>,
}

/// A finalist, re-run at double length.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub(crate) struct Confirmed {
    /// sha256 of the effective configuration.
    pub config_sha256: String,
    /// Its throughput at search length.
    pub search_throughput: f64,
    /// Its measurements at double length.
    pub confirmed: Measured,
}

/// Why the search ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum StopReason {
    /// A whole pass changed nothing.
    Converged,
    /// `--budget-min` ran out.
    Budget,
    /// The pass limit was reached.
    PassLimit,
}

/// The result of a run.
#[derive(Debug, Clone)]
pub(crate) struct Outcome {
    /// The starting configuration, as measured.
    pub base: Measured,
    /// The chosen configuration.
    pub best_config: EngineConfig,
    /// The chosen configuration, as confirmed.
    pub best: Confirmed,
    /// Every finalist, best first.
    pub finalists: Vec<Confirmed>,
    /// Every candidate considered.
    pub trace: Vec<TraceRow>,
    /// Why the search ended.
    pub stop: StopReason,
    /// Passes completed.
    pub passes: u32,
}
