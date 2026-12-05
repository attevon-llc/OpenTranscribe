//! Arithmetic of the "alone versus together" comparison.

use serde::Serialize;

/// Median of `values`; `None` when empty.
#[must_use]
pub fn median(values: &[f64]) -> Option<f64> {
    spike_common::stats::percentile(values, 50.0)
}

/// How two engines affect each other when they run at the same time on the same audio.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct Contention {
    /// Engine A's run time together divided by its run time alone (1.0 = unaffected).
    pub slowdown_a: f64,
    /// Engine B's slowdown.
    pub slowdown_b: f64,
    /// Fraction of the shorter engine's time that ran concurrently with the other:
    /// `(alone_a + alone_b - together_wall) / min(alone_a, alone_b)`, clamped to `[0, 1]`.
    /// 1.0 is perfect overlap, 0.0 is serialisation.
    pub overlap: f64,
}

/// Compare per-engine medians alone with the wall time of running both together.
#[must_use]
pub fn contention(
    alone_a: f64,
    alone_b: f64,
    together_a: f64,
    together_b: f64,
    together_wall: f64,
) -> Option<Contention> {
    let shorter = alone_a.min(alone_b);
    (alone_a > 0.0 && alone_b > 0.0 && shorter > 0.0).then(|| Contention {
        slowdown_a: together_a / alone_a,
        slowdown_b: together_b / alone_b,
        overlap: ((alone_a + alone_b - together_wall) / shorter).clamp(0.0, 1.0),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn perfect_overlap_and_no_slowdown() {
        let c = contention(10.0, 4.0, 10.0, 4.0, 10.0).unwrap();
        assert!((c.overlap - 1.0).abs() < 1e-12);
        assert!((c.slowdown_a - 1.0).abs() < 1e-12);
    }

    #[test]
    fn full_serialisation_has_zero_overlap() {
        let c = contention(10.0, 4.0, 10.0, 4.0, 14.0).unwrap();
        assert!(c.overlap.abs() < 1e-12);
    }

    #[test]
    fn contention_shows_as_slowdown_and_partial_overlap() {
        let c = contention(10.0, 4.0, 12.0, 6.0, 12.0).unwrap();
        assert!((c.slowdown_a - 1.2).abs() < 1e-12);
        assert!((c.slowdown_b - 1.5).abs() < 1e-12);
        assert!((c.overlap - 0.5).abs() < 1e-12);
    }

    #[test]
    fn a_zero_alone_time_is_not_a_comparison() {
        assert!(contention(0.0, 4.0, 1.0, 1.0, 1.0).is_none());
        assert_eq!(median(&[3.0, 1.0, 2.0]), Some(2.0));
    }
}
