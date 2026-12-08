//! Spike X (plan 6.2): contention between a live-style kernel chain (B) and heavy batch kernels (A).
//!
//! Pure parts live here (modes, statistics, the decision rule) so they are unit tested without a
//! GPU. `harness` drives the two workloads over a [`harness::Rig`]; `cuda` is the GPU rig and
//! `fake` the CPU-only rig behind `--dry-run`.

pub mod cuda;
pub mod fake;
pub mod harness;

use serde::Serialize;
use spike_common::stats::percentile;

/// How A and B share the card.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    /// B only.
    Alone,
    /// A and B on default-priority streams.
    Default,
    /// B on the highest-priority stream, A on the lowest.
    Priority,
    /// A and B default priority, serialised by a host mutex (A per batch, B per chain).
    Gate,
}

impl Mode {
    /// Every mode in run order.
    pub const ALL: [Self; 4] = [Self::Alone, Self::Default, Self::Priority, Self::Gate];

    /// The name used in the output.
    #[must_use]
    pub fn name(self) -> &'static str {
        match self {
            Self::Alone => "alone",
            Self::Default => "default",
            Self::Priority => "priority",
            Self::Gate => "gate",
        }
    }

    /// Whether A runs at all.
    #[must_use]
    pub fn runs_heavy(self) -> bool {
        self != Self::Alone
    }

    /// Whether A and B take a shared host mutex.
    #[must_use]
    pub fn gated(self) -> bool {
        self == Self::Gate
    }

    /// Stream priorities `(heavy, chain)` given the device range `(least, greatest)`; numerically
    /// smaller is higher priority (CUDA runtime API `cudaDeviceGetStreamPriorityRange`).
    #[must_use]
    pub fn priorities(self, range: (i32, i32)) -> (i32, i32) {
        match self {
            Self::Priority => (range.0, range.1),
            _ => (0, 0),
        }
    }
}

/// Parse a comma list of mode names.
///
/// # Errors
///
/// Returns the unknown name.
pub fn parse_modes(list: &str) -> Result<Vec<Mode>, String> {
    list.split(',')
        .map(str::trim)
        .map(|n| {
            Mode::ALL
                .into_iter()
                .find(|m| m.name() == n)
                .ok_or_else(|| format!("unknown mode {n:?} (alone, default, priority, gate)"))
        })
        .collect()
}

/// `(mode, heavy_ms)` cells to run: `alone` once with no heavy size, every other mode per size.
#[must_use]
pub fn plan_cells(modes: &[Mode], heavy_ms: &[u32]) -> Vec<(Mode, Option<u32>)> {
    let mut cells = Vec::new();
    for &mode in modes {
        if mode.runs_heavy() {
            cells.extend(heavy_ms.iter().map(|&ms| (mode, Some(ms))));
        } else {
            cells.push((mode, None));
        }
    }
    cells
}

/// Chain latency distribution in milliseconds (nearest linear-interpolated percentiles).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Latency {
    /// Samples.
    pub n: usize,
    /// Median.
    pub p50: f64,
    /// 95th percentile.
    pub p95: f64,
    /// 99th percentile.
    pub p99: f64,
    /// Worst sample.
    pub max: f64,
}

impl Latency {
    /// Summarise `ms`; `None` when empty.
    #[must_use]
    pub fn of(ms: &[f64]) -> Option<Self> {
        Some(Self {
            n: ms.iter().filter(|v| !v.is_nan()).count(),
            p50: percentile(ms, 50.0)?,
            p95: percentile(ms, 95.0)?,
            p99: percentile(ms, 99.0)?,
            max: percentile(ms, 100.0)?,
        })
    }
}

/// The ratio of priority-mode p95 to alone p95 at or under which stream priority is enough.
pub const PRIORITY_P95_RATIO: f64 = 2.0;
/// The heavy-kernel size the decision rule is judged at.
pub const DECISION_HEAVY_MS: u32 = 10;

/// The printed rule, verbatim from plan 6.2.
pub const RULE_TEXT: &str = "priority mode brings B's p95 within 2x of alone at 10 ms A-kernels: build G2 (stream priority) first; otherwise build G1 (turn gate)";

/// Which gate to build first.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    /// Build G2, stream priority.
    G2,
    /// Build G1, host turn gate.
    G1,
    /// Not enough measurements (alone or priority at 10 ms missing).
    Undetermined,
}

/// Apply the decision rule to B's p95 alone and in priority mode at 10 ms A-kernels.
#[must_use]
pub fn decide(alone_p95: Option<f64>, priority_p95: Option<f64>) -> Decision {
    match (alone_p95, priority_p95) {
        (Some(alone), Some(prio)) if alone > 0.0 => {
            if prio <= PRIORITY_P95_RATIO * alone {
                Decision::G2
            } else {
                Decision::G1
            }
        }
        _ => Decision::Undetermined,
    }
}

/// Heavy-kernel iterations that make one kernel take `target_ms`, from a timed probe of
/// `probe_iters` that took `probe_ms`. At least 1.
#[must_use]
pub fn scale_iters(probe_iters: u32, probe_ms: f64, target_ms: f64) -> u32 {
    if probe_ms <= 0.0 || target_ms <= 0.0 {
        return 1;
    }
    let scaled = f64::from(probe_iters) * target_ms / probe_ms;
    scaled.round().clamp(1.0, f64::from(u32::MAX)) as u32
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn latency_percentiles_of_one_to_hundred() {
        let ms: Vec<f64> = (1..=100).map(f64::from).collect();
        let l = Latency::of(&ms).expect("non-empty");
        assert_eq!(l.n, 100);
        assert!((l.p50 - 50.5).abs() < 1e-9);
        assert!((l.p95 - 95.05).abs() < 1e-9);
        assert!((l.p99 - 99.01).abs() < 1e-9);
        assert!((l.max - 100.0).abs() < 1e-9);
        assert!(Latency::of(&[]).is_none());
    }

    #[test]
    fn decision_rule_is_two_times_alone() {
        assert_eq!(decide(Some(10.0), Some(20.0)), Decision::G2);
        assert_eq!(decide(Some(10.0), Some(20.1)), Decision::G1);
        assert_eq!(decide(None, Some(1.0)), Decision::Undetermined);
        assert_eq!(decide(Some(10.0), None), Decision::Undetermined);
        assert_eq!(decide(Some(0.0), Some(1.0)), Decision::Undetermined);
    }

    #[test]
    fn priority_mode_puts_chain_at_greatest_and_heavy_at_least() {
        // CUDA: least = 0, greatest = -5 on current cards; smaller is higher priority.
        assert_eq!(Mode::Priority.priorities((0, -5)), (0, -5));
        for m in [Mode::Alone, Mode::Default, Mode::Gate] {
            assert_eq!(m.priorities((0, -5)), (0, 0));
        }
    }

    #[test]
    fn only_gate_is_gated_and_alone_has_no_heavy() {
        assert!(Mode::Gate.gated());
        assert!(!Mode::Priority.gated());
        assert!(!Mode::Alone.runs_heavy());
        assert!(Mode::Default.runs_heavy());
    }

    #[test]
    fn modes_parse_and_reject_unknown() {
        assert_eq!(
            parse_modes("alone, gate").expect("valid"),
            vec![Mode::Alone, Mode::Gate]
        );
        assert!(parse_modes("alone,bogus").is_err());
    }

    #[test]
    fn cells_run_alone_once_and_others_per_size() {
        let cells = plan_cells(&Mode::ALL, &[2, 10, 50]);
        assert_eq!(cells.len(), 1 + 3 * 3);
        assert_eq!(cells[0], (Mode::Alone, None));
        assert_eq!(cells[4], (Mode::Priority, Some(2)));
    }

    #[test]
    fn iterations_scale_linearly_to_the_target() {
        assert_eq!(scale_iters(1000, 2.0, 10.0), 5000);
        assert_eq!(scale_iters(1000, 0.0, 10.0), 1);
        assert_eq!(scale_iters(1, 1000.0, 1.0), 1);
    }
}
