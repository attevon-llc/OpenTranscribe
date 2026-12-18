//! From one run's scrapes, load report, VRAM peak and engine log to the `ot-tune-cell/v1`
//! document the tuner reads (`tune::measure::Measurement`).
//!
//! Throughput is the load generator's: audio seconds of the jobs that finished inside the window,
//! over the window. The live p95s are the engine's own, from its histograms: the scrape at the
//! end minus the scrape at the start, so a warm-up before the run never counts. The gate keys are
//! those of `docs/results/benchmark-corpus/parity_thresholds.json`; the metrics are those of plan
//! section 6.1.

use std::collections::BTreeMap;

use super::prom::Scrape;
use crate::capacity::trial::lag_key;
use crate::load::summary::LoadReport;
use crate::tune::measure::{CELL_SCHEMA, LiveP95, Measurement};

/// Bytes in a MiB: `vram_peak_mb` and `gpu.vram_budget_mb` are mebibytes.
const MIB: u64 = 1024 * 1024;

/// One gate key and the histogram that measures it server-side.
struct Row {
    key: &'static str,
    metric: &'static str,
    filter: &'static [(&'static str, &'static str)],
}

const STREAMING: &[(&str, &str)] = &[("engine", "nvidia_streaming")];

const ROWS: [Row; 7] = [
    Row {
        key: "live.transport.ingress_ms",
        metric: "ot_engine_live_ingress_seconds",
        filter: &[],
    },
    Row {
        key: "live.streaming.chunk_ms",
        metric: "ot_engine_live_chunk_latency_seconds",
        filter: STREAMING,
    },
    Row {
        key: "live.streaming.first_word_ms",
        metric: "ot_engine_live_word_latency_seconds",
        filter: &[("engine", "nvidia_streaming"), ("kind", "partial")],
    },
    Row {
        key: "live.streaming.eou_final_ms",
        metric: "ot_engine_live_eou_latency_seconds",
        filter: STREAMING,
    },
    Row {
        key: "live.diar.label_ms",
        metric: "ot_engine_live_speaker_label_seconds",
        filter: &[],
    },
    Row {
        key: "live.vp.identity_ms",
        metric: "ot_engine_live_identity_seconds",
        filter: &[],
    },
    Row {
        key: "live.vp.sync_ms",
        metric: "ot_engine_live_voiceprint_sync_seconds",
        filter: &[],
    },
];

/// The server-side p95 of every row the engine reported over the run (`n` 0 when it reported
/// none: the tuner then treats the row as unmeasured).
///
/// # Errors
///
/// A message when a histogram went down between the scrapes: the engine restarted.
pub(crate) fn live_rows(
    before: &Scrape,
    after: &Scrape,
) -> Result<BTreeMap<String, LiveP95>, String> {
    ROWS.iter()
        .map(|row| {
            let (b, a) = (
                before.buckets(row.metric, row.filter),
                after.buckets(row.metric, row.filter),
            );
            let delta = a.since(&b).ok_or_else(|| {
                format!(
                    "{} went down during the run: the engine restarted",
                    row.metric
                )
            })?;
            let p95_ms = delta.quantile(0.95).map_or(0.0, |s| s * 1000.0);
            Ok((
                row.key.to_owned(),
                LiveP95 {
                    p95_ms,
                    n: delta.count(),
                },
            ))
        })
        .collect()
}

/// The lag of each type of event at the client, as rows beside the engine's own
/// (`live.client.partial_transit_ms`, `live.client.<type>_lag_ms`, see `load::lag`): the re-decode
/// engines have no word bound in the thresholds file yet, so `live-capacity` holds their partial
/// transit to their cadence, and every engine's `degraded` events break a count.
fn client_lag_rows(report: &LoadReport) -> impl Iterator<Item = (String, LiveP95)> + '_ {
    report
        .live
        .iter()
        .flat_map(|l| &l.event_lag_ms)
        .map(|(kind, h)| {
            (
                lag_key(kind),
                LiveP95 {
                    p95_ms: h.p95_ms,
                    n: h.count,
                },
            )
        })
}

/// What one run left behind.
#[derive(Debug)]
pub(crate) struct Observed<'a> {
    /// The load generator's report.
    pub report: &'a LoadReport,
    /// `/metrics` before the load.
    pub before: &'a Scrape,
    /// `/metrics` after it.
    pub after: &'a Scrape,
    /// Highest `memory.used` of the card during the run, bytes.
    pub vram_peak_bytes: u64,
    /// Lines of the engine's log that say device memory ran out, during the run.
    pub oom_lines: u64,
}

/// The `ot-tune-cell/v1` measurement of `seen`.
///
/// # Errors
///
/// A message when the engine restarted during the run, or when no job completed and none ran out
/// of memory (the harness is wrong, not the candidate: the tuner must stop, not score a zero).
pub(crate) fn measurement(seen: &Observed<'_>) -> Result<Measurement, String> {
    let mut live = live_rows(seen.before, seen.after)?;
    live.extend(client_lag_rows(seen.report));
    let batch = seen.report.batch.as_ref();
    if let Some(b) = batch.filter(|b| b.completed == 0 && b.failed > 0 && seen.oom_lines == 0) {
        return Err(format!(
            "every batch job failed and none ran out of memory: {}",
            b.failures.join("; ")
        ));
    }
    let rejections =
        |name: &str| (seen.after.sum(name, &[]) - seen.before.sum(name, &[])).max(0.0) as u64;
    // Admission refuses jobs; a live session is refused as busy. Each side is counted by the
    // engine and by the client, and the larger count of each is kept.
    let batch_by_engine = rejections("ot_engine_admission_rejections_total");
    let batch_by_client = batch.map_or(0, |b| b.exhausted);
    let live_by_engine = rejections("ot_engine_live_busy_total");
    let live_by_client = seen
        .report
        .live
        .as_ref()
        .map_or(0, |l| l.failed_sessions.len() as u64);
    let batch_refusals = batch_by_engine.max(batch_by_client);
    Ok(Measurement {
        schema: CELL_SCHEMA.to_owned(),
        audio_s_per_s: batch.map_or(0.0, |b| b.audio_s_per_s),
        live_sessions: seen.report.live.as_ref().map_or(0, |l| {
            l.sessions
                .saturating_sub(u32::try_from(l.failed_sessions.len()).unwrap_or(u32::MAX))
        }),
        live,
        vram_peak_mb: seen.vram_peak_bytes.div_ceil(MIB),
        oom_events: seen.oom_lines,
        resource_exhausted: batch_refusals + live_by_engine.max(live_by_client),
        batch_refusals,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::load::batch::{BatchStats, Timing};
    use crate::load::lag::LagSummary;
    use crate::load::mix::{Arrival, LoadMix};
    use crate::load::summary::{BatchReport, LiveReport};
    use std::time::Duration;

    const BEFORE: &str = "\
ot_engine_live_chunk_latency_seconds_bucket{engine=\"nvidia_streaming\",le=\"0.1\"} 100\n\
ot_engine_live_chunk_latency_seconds_bucket{engine=\"nvidia_streaming\",le=\"0.2\"} 100\n\
ot_engine_live_chunk_latency_seconds_bucket{engine=\"nvidia_streaming\",le=\"+Inf\"} 100\n";
    const AFTER: &str = "\
ot_engine_live_chunk_latency_seconds_bucket{engine=\"nvidia_streaming\",le=\"0.1\"} 190\n\
ot_engine_live_chunk_latency_seconds_bucket{engine=\"nvidia_streaming\",le=\"0.2\"} 200\n\
ot_engine_live_chunk_latency_seconds_bucket{engine=\"nvidia_streaming\",le=\"+Inf\"} 200\n\
ot_engine_admission_rejections_total{reason=\"queue_full\"} 2\n";

    /// A gate row whose series the engine never exports has n = 0 in every cell and judges
    /// nothing: each row must name a series (with its labels) the engine registers.
    #[test]
    fn every_row_reads_a_series_the_engine_registers() {
        let text = ot_engine_core::metrics::EngineMetrics::default()
            .render()
            .unwrap();
        let scrape = Scrape::parse(&text);
        let unfed: Vec<&str> = ROWS
            .iter()
            .filter(|row| scrape.buckets(row.metric, row.filter).is_empty())
            .map(|row| row.metric)
            .collect();
        assert!(unfed.is_empty(), "not registered by the engine: {unfed:?}");
    }

    fn report(completed: u64, failed: u64) -> LoadReport {
        let mix = LoadMix::from_json(
            r#"{"schema":"ot-load-mix/v1","seed":1,"live":[{"engine":"auto","sessions":4,"stagger_s":1,
            "corpus":{"manifest":"m.json","root":"/r"}}]}"#,
        )
        .unwrap();
        let mut r = LoadReport::new(&mix, 60.0);
        let stats = BatchStats {
            completed,
            failed,
            audio_s: 6000.0,
            failures: vec!["bad path".into()],
            ..BatchStats::default()
        };
        let timing = Timing {
            window: Duration::from_secs(60),
            grace: Duration::from_secs(1),
        };
        r.batch = Some(BatchReport::new(
            Arrival::ClosedLoop { clients: 1 },
            timing,
            &stats,
        ));
        r.live = Some(LiveReport::new(
            4,
            vec!["s3".into()],
            LagSummary {
                events: 0,
                errors: 0,
                by_type: BTreeMap::new(),
            },
        ));
        r
    }

    #[test]
    fn the_p95_is_taken_from_the_difference_of_the_scrapes_not_from_the_end_alone() {
        let (before, after) = (Scrape::parse(BEFORE), Scrape::parse(AFTER));
        let rows = live_rows(&before, &after).unwrap();
        let chunk = rows["live.streaming.chunk_ms"];
        // 100 new observations: 90 at or below 0.1 s, 10 in (0.1, 0.2]. Rank 95 is the 5th of
        // those 10: 0.1 + 0.1 * 5 / 10 = 0.15 s. The end scrape alone would give 0.1 + 0.1 *
        // (190 - 190) / 10 = 0.1 s.
        assert_eq!(chunk.n, 100);
        assert!((chunk.p95_ms - 150.0).abs() < 1e-6, "{}", chunk.p95_ms);
        assert_eq!(rows["live.diar.label_ms"].n, 0);
    }

    #[test]
    fn a_run_is_one_document_with_throughput_peak_in_mib_and_refusals() {
        let (before, after) = (Scrape::parse(BEFORE), Scrape::parse(AFTER));
        let r = report(3, 0);
        let m = measurement(&Observed {
            report: &r,
            before: &before,
            after: &after,
            vram_peak_bytes: 9000 * MIB + 1,
            oom_lines: 0,
        })
        .unwrap();
        assert!((m.audio_s_per_s - 100.0).abs() < 1e-9);
        // Two batch jobs refused by admission and one live session that failed: three refusals,
        // two of them batch, which a capacity search reports and does not count against live.
        assert_eq!(
            (
                m.live_sessions,
                m.vram_peak_mb,
                m.resource_exhausted,
                m.batch_refusals
            ),
            (3, 9001, 3, 2)
        );
        // The document the tuner parses.
        assert!(Measurement::from_json(&serde_json::to_string(&m).unwrap()).is_ok());
    }

    #[test]
    fn what_the_sessions_saw_is_reported_as_client_lag_rows_beside_the_engines_own() {
        use crate::load::hist::LatencyHist;

        let (before, after) = (Scrape::parse(BEFORE), Scrape::parse(AFTER));
        let mut r = report(3, 0);
        let mut hist = LatencyHist::new();
        for ms in [100, 120, 400] {
            hist.record(Duration::from_millis(ms));
        }
        if let Some(live) = r.live.as_mut() {
            live.event_lag_ms
                .insert("partial".to_owned(), hist.summary().unwrap());
        }
        let m = measurement(&Observed {
            report: &r,
            before: &before,
            after: &after,
            vram_peak_bytes: 0,
            oom_lines: 0,
        })
        .unwrap();
        let partial = m.live["live.client.partial_transit_ms"];
        assert_eq!(partial.n, 3);
        assert!(partial.p95_ms >= 390.0, "{}", partial.p95_ms);
        assert!(m.live.contains_key("live.streaming.chunk_ms"));
    }

    #[test]
    fn a_run_where_every_job_failed_without_running_out_of_memory_is_a_broken_harness() {
        let (before, after) = (Scrape::parse(BEFORE), Scrape::parse(AFTER));
        let r = report(0, 5);
        let seen = |oom_lines| Observed {
            report: &r,
            before: &before,
            after: &after,
            vram_peak_bytes: 0,
            oom_lines,
        };
        assert!(measurement(&seen(0)).unwrap_err().contains("bad path"));
        // Out of memory is a measurement: the candidate does not fit.
        assert_eq!(measurement(&seen(2)).unwrap().oom_events, 2);
    }

    #[test]
    fn counters_that_went_down_mean_the_engine_restarted() {
        let (before, after) = (Scrape::parse(AFTER), Scrape::parse(BEFORE));
        assert!(
            live_rows(&before, &after)
                .unwrap_err()
                .contains("restarted")
        );
    }
}
