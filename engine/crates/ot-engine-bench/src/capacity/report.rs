//! What a capacity run found: the result document (`ot-live-capacity/v1`) and the operator file an
//! owner keeps, which sets the measured slots with the row, date and command that measured them
//! (the same provenance every measured profile value carries).

use std::collections::BTreeMap;
use std::fmt::Write as _;

use ot_engine_config::LiveConfig;
use serde::Serialize;

use super::engine::Engine;
use super::knee::{Knee, Trial, Verdict};

/// `schema` of the result document.
pub(crate) const REPORT_SCHEMA: &str = "ot-live-capacity/v1";

/// One engine's search.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub(crate) struct EngineResult {
    /// The engine.
    pub engine: Engine,
    /// The configuration key the capacity is written to.
    pub key: &'static str,
    /// The most sessions the search was allowed to try.
    pub ceiling: u32,
    /// The highest count that kept every bound; 0 when even one session broke one.
    pub kept: u32,
    /// The lowest count that broke a bound.
    pub broke_at: Option<u32>,
    /// Every count played.
    pub trials: Vec<Trial>,
    /// The p95 bound of each row this engine was held to, milliseconds (the partial-lag bound is
    /// per engine family).
    pub bounds_ms: BTreeMap<String, f64>,
}

impl EngineResult {
    /// The result of `engine`'s search `knee`.
    #[must_use]
    pub(crate) fn new(engine: Engine, ceiling: u32, knee: Knee) -> Self {
        Self {
            engine,
            key: engine.key(),
            ceiling,
            kept: knee.kept,
            broke_at: knee.broke_at,
            trials: knee.trials,
            bounds_ms: BTreeMap::new(),
        }
    }

    /// Whether at least one session kept every bound. A search that kept none is still a
    /// measurement: its capacity is 0.
    #[must_use]
    pub(crate) const fn kept_any(&self) -> bool {
        self.kept > 0
    }

    /// The reasons the first count that broke gave, one line each.
    fn reasons(&self) -> Vec<&str> {
        let broke = self
            .broke_at
            .and_then(|n| self.trials.iter().find(|t| t.sessions == n));
        match broke.map(|t| &t.verdict) {
            Some(Verdict::Broke { reasons }) => reasons.iter().map(String::as_str).collect(),
            _ => Vec::new(),
        }
    }

    /// One line saying what the search found.
    #[must_use]
    pub(crate) fn summary(&self) -> String {
        let key = self.key;
        let why = self.reasons().join("; ");
        match (self.kept, self.broke_at) {
            (0, _) => {
                format!("{key}: even 1 session broke a bound ({why}); its capacity is written as 0")
            }
            (kept, None) => format!(
                "{key}: {kept} sessions kept every bound, which is the ceiling: raise --max-sessions to find where it breaks"
            ),
            (kept, Some(broke)) => {
                format!("{key}: {kept} sessions kept every bound; {broke} broke: {why}")
            }
        }
    }
}

/// The result document.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub(crate) struct Report {
    /// [`REPORT_SCHEMA`].
    pub schema: &'static str,
    /// The shipped profile the run started from.
    pub profile: String,
    /// The UTC date of the run.
    pub date: String,
    /// The command line that was run.
    pub command: String,
    /// Length of one run, seconds.
    pub seconds: u64,
    /// Runs per count; a count is kept only when every run keeps every bound.
    pub runs: u32,
    /// One entry per engine measured.
    pub engines: Vec<EngineResult>,
}

/// One line of a comment: line breaks in `text` cannot end the comment.
fn line(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// The operator file for `report`: the capacity of every engine it measured, 0 for one that could
/// not keep even one session (with the bound that broke beside it), and the starting
/// configuration's value for the engines it did not measure.
#[must_use]
pub(crate) fn tune_file(report: &Report, start: &LiveConfig) -> String {
    let value = |engine: Engine| {
        report
            .engines
            .iter()
            .find(|r| r.engine == engine)
            .map_or_else(|| engine.slots(start), |r| r.kept)
    };
    let mut out = String::new();
    let _ = writeln!(
        out,
        "# Live capacity of profile {} measured on {} by `ot-engine-bench live-capacity`.",
        report.profile, report.date
    );
    let _ = writeln!(out, "# measured by: {}", line(&report.command));
    let _ = writeln!(
        out,
        "# {} s per run, {} run(s) per count; a count is kept when every run holds every bound:",
        report.seconds, report.runs
    );
    for r in &report.engines {
        let _ = writeln!(out, "# {}", line(&r.summary()));
        for (row, bound) in &r.bounds_ms {
            let _ = writeln!(out, "#   {row} p95 <= {bound} ms");
        }
    }
    let mut unmeasured = Vec::new();
    for engine in Engine::ALL {
        let measured = report.engines.iter().any(|r| r.engine == engine);
        if !measured {
            let _ = writeln!(
                out,
                "# {}: not measured here; the value is the starting configuration's.",
                engine.key()
            );
            if engine.slots(start) > 0 {
                unmeasured.push(engine.key());
            }
        }
    }
    out.push_str("[live]\n");
    let _ = writeln!(out, "max_streams = {}", value(Engine::NvidiaStreaming));
    let _ = writeln!(
        out,
        "max_redecode_sessions = {{ parakeet = {}, whisper = {} }}",
        value(Engine::Parakeet),
        value(Engine::Whisper)
    );
    if unmeasured.is_empty() {
        out.push_str("capacity_source = \"measured\"\n");
    } else {
        let _ = writeln!(
            out,
            "# capacity_source stays as the starting configuration has it: {} has slots nobody measured.",
            unmeasured.join(", ")
        );
    }
    out
}

#[cfg(test)]
mod tests {
    use ot_engine_config::{CapacitySource, check_file};

    use super::*;

    fn knee(kept: u32, broke_at: Option<u32>) -> Knee {
        let mut trials: Vec<Trial> = (1..=kept)
            .map(|sessions| Trial {
                sessions,
                verdict: Verdict::Kept,
            })
            .collect();
        if let Some(sessions) = broke_at {
            trials.push(Trial {
                sessions,
                verdict: Verdict::Broke {
                    reasons: vec!["live.streaming.chunk_ms p95 160.0 ms > 150.0 ms".to_owned()],
                },
            });
        }
        Knee {
            kept,
            broke_at,
            trials,
        }
    }

    fn report(engines: Vec<EngineResult>) -> Report {
        Report {
            schema: REPORT_SCHEMA,
            profile: "rtx3080ti-12g".to_owned(),
            date: "2026-12-09".to_owned(),
            command: "ot-engine-bench live-capacity\n  --profile rtx3080ti-12g".to_owned(),
            seconds: 120,
            runs: 2,
            engines,
        }
    }

    fn start() -> LiveConfig {
        crate::tune::testing::base_config().live
    }

    #[test]
    fn the_operator_file_loads_and_carries_the_measured_slots_with_their_provenance() {
        let engines = vec![
            EngineResult::new(Engine::NvidiaStreaming, 64, knee(24, Some(25))),
            EngineResult::new(Engine::Parakeet, 64, knee(3, Some(4))),
        ];
        let text = tune_file(&report(engines), &start());
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("live-capacity.toml");
        std::fs::write(&path, &text).unwrap();
        let live = check_file(&path).unwrap().config.live;
        assert_eq!(live.max_streams, 24);
        assert_eq!(live.max_redecode_sessions.parakeet, 3);
        assert_eq!(
            live.max_redecode_sessions.whisper,
            start().max_redecode_sessions.whisper,
            "an engine that was not measured keeps the starting value"
        );
        for needle in [
            "measured on 2026-12-09",
            "measured by: ot-engine-bench live-capacity --profile rtx3080ti-12g",
            "live.max_streams: 24 sessions kept every bound; 25 broke: live.streaming.chunk_ms p95",
            "live.max_redecode_sessions.whisper: not measured here",
        ] {
            assert!(text.contains(needle), "{needle}\n{text}");
        }
    }

    fn loaded(text: &str) -> LiveConfig {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("live-capacity.toml");
        std::fs::write(&path, text).unwrap();
        check_file(&path).unwrap().config.live
    }

    #[test]
    fn the_file_says_measured_only_when_every_engine_that_has_slots_was_measured() {
        let all = vec![
            EngineResult::new(Engine::NvidiaStreaming, 64, knee(24, Some(25))),
            EngineResult::new(Engine::Parakeet, 64, knee(3, Some(4))),
            EngineResult::new(Engine::Whisper, 64, knee(2, Some(3))),
        ];
        let text = tune_file(&report(all), &start());
        assert_eq!(
            loaded(&text).capacity_source,
            CapacitySource::Measured,
            "{text}"
        );

        // The shipped start has provisional streaming slots, so leaving that engine out leaves
        // them unmeasured: the capacity stays provisional and the file says which.
        assert!(start().max_streams > 0);
        let rest = vec![
            EngineResult::new(Engine::Parakeet, 64, knee(3, Some(4))),
            EngineResult::new(Engine::Whisper, 64, knee(2, Some(3))),
        ];
        let text = tune_file(&report(rest.clone()), &start());
        assert_eq!(
            loaded(&text).capacity_source,
            CapacitySource::Provisional,
            "{text}"
        );
        assert!(
            text.contains("live.max_streams has slots nobody measured"),
            "{text}"
        );
        // A start with no streaming slot leaves no unmeasured slot behind.
        let mut no_streams = start();
        no_streams.max_streams = 0;
        let text = tune_file(&report(rest), &no_streams);
        assert_eq!(
            loaded(&text).capacity_source,
            CapacitySource::Measured,
            "{text}"
        );

        // Whisper keeps its starting slot, which nobody measured: the capacity stays provisional.
        let some = vec![EngineResult::new(Engine::Parakeet, 64, knee(3, Some(4)))];
        let text = tune_file(&report(some), &start());
        assert_eq!(
            loaded(&text).capacity_source,
            CapacitySource::Provisional,
            "{text}"
        );
        assert!(
            text.contains("live.max_redecode_sessions.whisper has slots nobody measured"),
            "{text}"
        );
    }

    #[test]
    fn an_engine_that_could_not_keep_one_session_is_written_as_0_slots() {
        let engines = vec![
            EngineResult::new(Engine::NvidiaStreaming, 64, knee(0, Some(1))),
            EngineResult::new(Engine::Whisper, 64, knee(2, Some(3))),
        ];
        let text = tune_file(&report(engines), &start());
        assert!(start().max_streams > 0);
        assert_eq!(loaded(&text).max_streams, 0, "{text}");
        assert!(text.contains("even 1 session broke a bound"), "{text}");
        assert!(
            text.contains("live.streaming.chunk_ms p95 160.0 ms"),
            "{text}"
        );
        // Every engine broke at one session: the file still sets them all to 0.
        let none = vec![EngineResult::new(Engine::Whisper, 64, knee(0, Some(1)))];
        let text = tune_file(&report(none), &start());
        assert_eq!(loaded(&text).max_redecode_sessions.whisper, 0, "{text}");
    }

    #[test]
    fn a_ceiling_that_held_says_to_raise_it() {
        let r = EngineResult::new(Engine::Parakeet, 8, knee(8, None));
        assert!(
            r.summary().contains("raise --max-sessions"),
            "{}",
            r.summary()
        );
    }
}
