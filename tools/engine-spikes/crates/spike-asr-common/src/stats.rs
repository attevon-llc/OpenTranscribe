//! Latency and throughput summaries shared by the spikes.

use serde::Serialize;

/// Distribution summary of a sample set.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Summary {
    /// Sample count.
    pub n: usize,
    /// Arithmetic mean.
    pub mean: f64,
    /// Minimum.
    pub min: f64,
    /// Median.
    pub p50: f64,
    /// 90th percentile.
    pub p90: f64,
    /// 95th percentile.
    pub p95: f64,
    /// 99th percentile.
    pub p99: f64,
    /// Maximum.
    pub max: f64,
}

/// Percentile by linear interpolation between closest ranks (the NumPy default), on a slice
/// that is already sorted ascending. Returns `None` for an empty slice.
#[must_use]
pub fn percentile_sorted(sorted: &[f64], p: f64) -> Option<f64> {
    let last = sorted.len().checked_sub(1)?;
    let rank = p.clamp(0.0, 1.0) * last as f64;
    let low = rank.floor() as usize;
    let high = rank.ceil() as usize;
    let (a, b) = (sorted.get(low)?, sorted.get(high)?);
    Some(a + (b - a) * (rank - low as f64))
}

/// Summarises `samples`; `None` when there are none. NaNs sort last and poison the max, so
/// callers filter them first.
#[must_use]
pub fn summarize(samples: &[f64]) -> Option<Summary> {
    let mut sorted = samples.to_vec();
    sorted.sort_by(f64::total_cmp);
    let pick = |p| percentile_sorted(&sorted, p);
    Some(Summary {
        n: sorted.len(),
        mean: sorted.iter().sum::<f64>() / sorted.len() as f64,
        min: *sorted.first()?,
        p50: pick(0.5)?,
        p90: pick(0.9)?,
        p95: pick(0.95)?,
        p99: pick(0.99)?,
        max: *sorted.last()?,
    })
}

/// Median of `samples`, `None` when empty.
#[must_use]
pub fn median(samples: &[f64]) -> Option<f64> {
    let mut sorted = samples.to_vec();
    sorted.sort_by(f64::total_cmp);
    percentile_sorted(&sorted, 0.5)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn percentiles_interpolate() {
        let s = [1.0, 2.0, 3.0, 4.0, 5.0];
        assert_eq!(percentile_sorted(&s, 0.0), Some(1.0));
        assert_eq!(percentile_sorted(&s, 0.5), Some(3.0));
        assert_eq!(percentile_sorted(&s, 0.9), Some(4.6));
        assert_eq!(percentile_sorted(&s, 1.0), Some(5.0));
        assert_eq!(percentile_sorted(&[], 0.5), None);
    }

    #[test]
    fn summary_matches_hand_values() {
        let summary = summarize(&[10.0, 30.0, 20.0, 40.0]).unwrap();
        assert_eq!(summary.n, 4);
        assert_eq!(summary.mean, 25.0);
        assert_eq!(summary.p50, 25.0);
        assert_eq!((summary.min, summary.max), (10.0, 40.0));
        assert!(summarize(&[]).is_none());
    }

    #[test]
    fn median_of_even_and_odd() {
        assert_eq!(median(&[3.0, 1.0, 2.0]), Some(2.0));
        assert_eq!(median(&[4.0, 1.0, 2.0, 3.0]), Some(2.5));
    }
}
