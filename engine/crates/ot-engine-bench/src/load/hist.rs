//! Latency histograms of the load generator.
//!
//! A thin layer over `hdrhistogram` (the HdrHistogram of Gil Tene: fixed relative error at any
//! magnitude, no per-sample memory), recording microseconds to three significant digits and
//! reporting milliseconds. Docs: <https://docs.rs/hdrhistogram/7.6.0/hdrhistogram/> (`record`,
//! `value_at_quantile`, `count_between`).

use std::time::Duration;

use hdrhistogram::Histogram;
use serde::{Deserialize, Serialize};

/// Longest value recorded: one hour; a longer one is clamped to it.
const MAX_US: u64 = 3_600_000_000;
/// Cumulative bucket edges of the report, milliseconds (a 1-2-5 series, so a plot is readable).
const EDGES_MS: [f64; 16] = [
    1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0, 500.0, 1_000.0, 2_000.0, 5_000.0, 10_000.0,
    30_000.0, 60_000.0, 300_000.0,
];

/// One histogram.
#[derive(Debug, Clone)]
pub(crate) struct LatencyHist {
    inner: Histogram<u64>,
}

/// One cumulative bucket of the report.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Bucket {
    /// Upper edge, milliseconds.
    pub le_ms: f64,
    /// Observations at or below it.
    pub count: u64,
}

/// What a report keeps of a histogram.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HistSummary {
    /// Observations.
    pub count: u64,
    /// Smallest, milliseconds.
    pub min_ms: f64,
    /// Median.
    pub p50_ms: f64,
    /// 95th percentile.
    pub p95_ms: f64,
    /// 99th percentile.
    pub p99_ms: f64,
    /// Largest.
    pub max_ms: f64,
    /// Mean.
    pub mean_ms: f64,
    /// Cumulative counts at 1-2-5 edges.
    pub buckets: Vec<Bucket>,
}

impl Default for LatencyHist {
    fn default() -> Self {
        Self::new()
    }
}

impl LatencyHist {
    /// An empty histogram.
    ///
    /// # Panics
    ///
    /// Never: the bounds are constants the library accepts.
    #[must_use]
    #[expect(
        clippy::expect_used,
        reason = "1 us to 1 h at 3 digits is a valid, constant configuration"
    )]
    pub(crate) fn new() -> Self {
        Self {
            inner: Histogram::new_with_bounds(1, MAX_US, 3).expect("constant bounds are valid"),
        }
    }

    /// Records one observation.
    pub(crate) fn record(&mut self, value: Duration) {
        let us = u64::try_from(value.as_micros())
            .unwrap_or(MAX_US)
            .clamp(1, MAX_US);
        // `record` only fails for a value above the highest trackable one, clamped above.
        let _ = self.inner.record(us);
    }

    /// Observations so far.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn count(&self) -> u64 {
        self.inner.len()
    }

    /// Adds every observation of `other`.
    pub(crate) fn merge(&mut self, other: &Self) {
        // Same bounds on both sides, so `add` cannot fail.
        let _ = self.inner.add(&other.inner);
    }

    /// The summary of what was recorded; `None` when nothing was.
    #[must_use]
    pub(crate) fn summary(&self) -> Option<HistSummary> {
        if self.inner.is_empty() {
            return None;
        }
        let ms = |us: u64| us as f64 / 1000.0;
        let buckets = EDGES_MS
            .iter()
            .map(|&le_ms| Bucket {
                le_ms,
                count: self.inner.count_between(0, (le_ms * 1000.0) as u64),
            })
            .collect();
        Some(HistSummary {
            count: self.inner.len(),
            min_ms: ms(self.inner.min()),
            p50_ms: ms(self.inner.value_at_quantile(0.5)),
            p95_ms: ms(self.inner.value_at_quantile(0.95)),
            p99_ms: ms(self.inner.value_at_quantile(0.99)),
            max_ms: ms(self.inner.max()),
            mean_ms: self.inner.mean() / 1000.0,
            buckets,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quantiles_of_one_to_a_hundred_ms_are_the_nearest_values() {
        let mut h = LatencyHist::new();
        for ms in 1..=100 {
            h.record(Duration::from_millis(ms));
        }
        let s = h.summary().unwrap();
        assert_eq!(s.count, 100);
        assert!((s.p50_ms - 50.0).abs() < 0.1, "{}", s.p50_ms);
        assert!((s.p95_ms - 95.0).abs() < 0.1, "{}", s.p95_ms);
        assert!((s.max_ms - 100.0).abs() < 0.1);
        assert!((s.mean_ms - 50.5).abs() < 0.1);
    }

    #[test]
    fn buckets_are_cumulative_and_count_what_is_at_or_below_each_edge() {
        let mut h = LatencyHist::new();
        for ms in [1, 3, 7, 70, 700] {
            h.record(Duration::from_millis(ms));
        }
        let s = h.summary().unwrap();
        let at = |le: f64| s.buckets.iter().find(|b| b.le_ms == le).unwrap().count;
        assert_eq!(
            (at(1.0), at(5.0), at(10.0), at(100.0), at(1_000.0)),
            (1, 2, 3, 4, 5)
        );
        assert!(s.buckets.windows(2).all(|w| w[0].count <= w[1].count));
    }

    #[test]
    fn an_empty_histogram_has_no_summary_and_a_huge_value_is_clamped() {
        let mut h = LatencyHist::new();
        assert!(h.summary().is_none());
        h.record(Duration::from_secs(10_000_000));
        assert!(h.summary().unwrap().max_ms < 3_605_000.0);
    }

    #[test]
    fn merging_adds_observations() {
        let (mut a, mut b) = (LatencyHist::new(), LatencyHist::new());
        a.record(Duration::from_millis(1));
        b.record(Duration::from_millis(2));
        a.merge(&b);
        assert_eq!(a.count(), 2);
    }
}
