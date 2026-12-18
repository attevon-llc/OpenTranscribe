//! The load report, `ot-load-report/v1`: one JSON document per run.

use std::collections::BTreeMap;

use serde::Serialize;

use super::batch::{BatchStats, Timing};
use super::corpus::Skipped;
use super::hist::HistSummary;
use super::lag::LagSummary;
use super::mix::{Arrival, LoadMix};

/// `schema` of a report.
pub(crate) const REPORT_SCHEMA: &str = "ot-load-report/v1";

/// What one run measured.
#[derive(Debug, Serialize)]
pub struct LoadReport {
    /// `REPORT_SCHEMA`.
    pub schema: &'static str,
    /// The mix's name.
    pub mix: String,
    /// The seed everything was drawn from.
    pub seed: u64,
    /// Length of the load window, seconds.
    pub window_s: f64,
    /// The batch side, when the mix has one.
    pub batch: Option<BatchReport>,
    /// The live side, when the mix has one.
    pub live: Option<LiveReport>,
    /// Manifests left out because they are optional and absent.
    pub skipped_corpora: Vec<Skipped>,
}

/// The batch side.
#[derive(Debug, Serialize)]
pub struct BatchReport {
    /// How jobs arrived.
    pub arrival: Arrival,
    /// The window and the grace.
    pub timing: Timing,
    /// Jobs submitted.
    pub submitted: u64,
    /// Jobs done inside the window.
    pub completed: u64,
    /// Jobs done after the window, inside the grace (not in the throughput).
    pub completed_after_window: u64,
    /// Jobs the engine failed.
    pub failed: u64,
    /// `RESOURCE_EXHAUSTED` answers.
    pub exhausted: u64,
    /// Jobs cancelled at the end of the grace.
    pub abandoned: u64,
    /// Audio seconds of the jobs done inside the window.
    pub audio_s: f64,
    /// `audio_s` over the window: the aggregate batch throughput.
    pub audio_s_per_s: f64,
    /// Submit-to-result time.
    pub latency: Option<HistSummary>,
    /// The first failure messages.
    pub failures: Vec<String>,
}

/// The live side.
#[derive(Debug, Serialize)]
pub struct LiveReport {
    /// Sessions the plan opened.
    pub sessions: u32,
    /// Messages of the sessions that failed.
    pub failed_sessions: Vec<String>,
    /// Server events received.
    pub events: u64,
    /// `error` events and connection problems seen.
    pub errors: u64,
    /// Event lag by event type (see [`super::lag`]).
    pub event_lag_ms: BTreeMap<String, HistSummary>,
}

impl BatchReport {
    /// The report of `stats` over `timing`.
    #[must_use]
    pub(crate) fn new(arrival: Arrival, timing: Timing, stats: &BatchStats) -> Self {
        let window = timing.window.as_secs_f64();
        Self {
            arrival,
            timing,
            submitted: stats.submitted,
            completed: stats.completed,
            completed_after_window: stats.completed_after_window,
            failed: stats.failed,
            exhausted: stats.exhausted,
            abandoned: stats.abandoned,
            audio_s: stats.audio_s,
            audio_s_per_s: if window > 0.0 {
                stats.audio_s / window
            } else {
                0.0
            },
            latency: stats.latency.summary(),
            failures: stats.failures.clone(),
        }
    }
}

impl LiveReport {
    /// The report of `sessions` sessions that `lag` was collected over.
    #[must_use]
    pub(crate) fn new(sessions: u32, failed_sessions: Vec<String>, lag: LagSummary) -> Self {
        Self {
            sessions,
            failed_sessions,
            events: lag.events,
            errors: lag.errors,
            event_lag_ms: lag.by_type,
        }
    }
}

impl LoadReport {
    /// A report with no side filled in yet.
    #[must_use]
    pub(crate) fn new(mix: &LoadMix, window_s: f64) -> Self {
        Self {
            schema: REPORT_SCHEMA,
            mix: mix.name.clone(),
            seed: mix.seed,
            window_s,
            batch: None,
            live: None,
            skipped_corpora: Vec::new(),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn throughput_is_credited_audio_over_the_window_not_over_the_wall_time() {
        let stats = BatchStats {
            completed: 3,
            audio_s: 3000.0,
            ..BatchStats::default()
        };
        let timing = Timing {
            window: Duration::from_secs(60),
            grace: Duration::from_secs(120),
        };
        let report = BatchReport::new(Arrival::ClosedLoop { clients: 1 }, timing, &stats);
        assert!((report.audio_s_per_s - 50.0).abs() < f64::EPSILON);
        let json = serde_json::to_value(&report).unwrap();
        assert_eq!(json["timing"]["window"], 60.0);
        assert_eq!(json["arrival"]["kind"], "closed_loop");
    }
}
