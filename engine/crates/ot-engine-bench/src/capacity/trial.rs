//! One session count of one engine, played against the batch background, and what judges it.
//!
//! A candidate is the starting configuration with only the engine under test given slots (as many
//! as the sessions the mix opens, so a refused session shows as `RESOURCE_EXHAUSTED`) and the other
//! live engines given none: each engine's capacity is its own, and the sum is not promised.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};

use ot_engine_config::EngineConfig;

use super::engine::Engine;
use super::knee::Verdict;
use crate::load::mix::{LiveSpec, LoadMix};
use crate::tune::constraints::{Constraints, Violation};
use crate::tune::measure::{CellEvaluator, EvalError, Measurement, RunSpec};
use crate::tune::process::ProcessEvaluator;

/// The starting configuration with `engine` given `sessions` slots and the other engines none.
#[must_use]
pub(crate) fn candidate(start: &EngineConfig, engine: Engine, sessions: u32) -> EngineConfig {
    let mut config = start.clone();
    for other in Engine::ALL {
        other.set_slots(&mut config.live, 0);
    }
    engine.set_slots(&mut config.live, sessions);
    config
}

/// Why a template cannot be turned into a capacity mix.
#[derive(Debug, thiserror::Error)]
pub(crate) enum MixError {
    /// Capacity is measured under load: without a batch side there is nothing to share the card.
    #[error(
        "the mix has no batch side: capacity is measured with batch jobs running beside the live sessions"
    )]
    NoBatch,
    /// Nothing to take the recordings and stagger of the sessions from.
    #[error("the mix has no live side: it must say which recordings the live sessions replay")]
    NoLive,
}

/// What runs beside the live sessions of a cell.
#[derive(Debug, Clone, Copy, PartialEq, Eq, clap::ValueEnum)]
pub(crate) enum BatchSide {
    /// The template's batch side: capacity under load.
    Mix,
    /// None: the live engine alone, for the per-stage budget (no capacity is written from it).
    None,
}

/// The template with its live side replaced by `sessions` sessions of `engine`: the recordings and
/// stagger of the template's entry for that engine (or of its first entry), and the batch side as
/// it is (dropped for [`BatchSide::None`]). Manifest paths are made absolute against `base`, so
/// the mix can be written elsewhere.
///
/// # Errors
///
/// [`MixError`] when the template lacks a live side, or a batch side `batch` asks for.
pub(crate) fn mix_for(
    template: &LoadMix,
    base: &Path,
    engine: Engine,
    sessions: u32,
    batch: BatchSide,
) -> Result<LoadMix, MixError> {
    if batch == BatchSide::Mix && template.batch.is_none() {
        return Err(MixError::NoBatch);
    }
    let from = template
        .live
        .iter()
        .find(|l| l.engine == engine.name())
        .or_else(|| template.live.first())
        .ok_or(MixError::NoLive)?;
    let mut mix = template.clone();
    if batch == BatchSide::None {
        mix.batch = None;
    }
    mix.live = vec![LiveSpec {
        engine: engine.name().to_owned(),
        sessions,
        ..from.clone()
    }];
    let absolute = |p: &mut PathBuf| {
        if p.is_relative() {
            *p = base.join(&*p);
        }
    };
    for corpus in mix
        .batch
        .iter_mut()
        .flat_map(|b| b.corpora.iter_mut())
        .chain(mix.live.iter_mut().map(|l| &mut l.corpus))
    {
        absolute(&mut corpus.manifest);
    }
    Ok(mix)
}

/// What a run is judged against.
#[derive(Debug, Clone)]
pub(crate) struct Bounds {
    /// The bounds of the p95 rows and the VRAM headroom (`tune::constraints`).
    pub constraints: Constraints,
    /// The card's `gpu.vram_budget_mb`, which the headroom is a fraction of.
    pub vram_budget_mb: u64,
}

/// The key under which the client-side lag of events of `kind` is reported (`load::lag`). A
/// `partial`'s `t` is the audio the server had received, so its lag is transit after the audio
/// arrived, not a word latency: its row is `partial_transit`. Every other type keeps `_lag`.
#[must_use]
pub(crate) fn lag_key(kind: &str) -> String {
    match kind {
        "partial" => "live.client.partial_transit_ms".to_owned(),
        _ => format!("live.client.{kind}_lag_ms"),
    }
}

/// A cell that was meant to run batch work beside the live sessions and finished none measured
/// nothing about sharing the card: it is invalid, not a count that kept or broke.
///
/// # Errors
///
/// A message saying so.
pub(crate) fn check_batch_ran(m: &Measurement, batch: BatchSide) -> Result<(), String> {
    if batch == BatchSide::Mix && m.audio_s_per_s <= 0.0 {
        return Err(
            "the batch side transcribed nothing during the run: the cell measured live alone, \
             not beside batch work (see the cell's scrapes and engine log)"
                .to_owned(),
        );
    }
    Ok(())
}

/// How a measurement of `sessions` live sessions is judged: every bound, that every session was
/// held (a session the engine refused or that failed to connect is a count that broke), and that
/// no session degraded. Refusals of batch jobs are in the measurement but break nothing: the
/// count is about live sessions. A session the card cannot keep up with stops sending partials and sends
/// `degraded` instead, so the partials that still arrive stay in bound however far behind the
/// count is: the lag bounds alone would keep a count whose finals trail by tens of seconds.
#[must_use]
pub(crate) fn judge(bounds: &Bounds, m: &Measurement, sessions: u32) -> Verdict {
    let mut reasons: Vec<String> = bounds
        .constraints
        .check(m, bounds.vram_budget_mb)
        .iter()
        .filter(|v| !matches!(v, Violation::ResourceExhausted { .. }))
        .map(ToString::to_string)
        .collect();
    let live_refusals = m.resource_exhausted.saturating_sub(m.batch_refusals);
    if live_refusals > 0 {
        reasons.push(format!(
            "{live_refusals} live session(s) refused (RESOURCE_EXHAUSTED or busy)"
        ));
    }
    if m.live_sessions < sessions {
        reasons.push(format!(
            "only {} of {sessions} sessions were held",
            m.live_sessions
        ));
    }
    let degraded = m.live.get(&lag_key("degraded")).map_or(0, |row| row.n);
    if degraded > 0 {
        reasons.push(format!(
            "{degraded} degraded event(s): a session fell behind and lost part of its live service"
        ));
    }
    if reasons.is_empty() {
        Verdict::Kept
    } else {
        Verdict::Broke { reasons }
    }
}

/// Plays one session count of one engine and returns the run's measurement.
pub(crate) trait LiveCell {
    /// Measure `engine` with `sessions` live sessions, one run.
    ///
    /// # Errors
    ///
    /// [`CellError`] when the run could not be made.
    fn measure(
        &mut self,
        engine: Engine,
        sessions: u32,
        run: RunSpec,
    ) -> Result<Measurement, CellError>;
}

/// Why a count could not be measured.
#[derive(Debug, thiserror::Error)]
pub(crate) enum CellError {
    /// The mix could not be derived.
    #[error(transparent)]
    Mix(#[from] MixError),
    /// The mix file could not be written.
    #[error("{path}: {source}")]
    Write {
        /// The file.
        path: String,
        /// The cause.
        #[source]
        source: std::io::Error,
    },
    /// The cell runner did not produce a measurement.
    #[error(transparent)]
    Eval(#[from] EvalError),
    /// The run produced a measurement that measured nothing ([`check_batch_ran`]).
    #[error("invalid cell: {0}")]
    Invalid(String),
}

/// Plays a count by one cell-runner process per run (`tune::process`).
#[derive(Debug)]
pub(crate) struct ProcessCells {
    /// The cell runner and its fixed arguments.
    pub runner: PathBuf,
    /// Fixed arguments of the runner.
    pub runner_args: Vec<OsString>,
    /// The template mix and the directory its relative paths are read from.
    pub template: LoadMix,
    /// Directory of the template file.
    pub template_dir: PathBuf,
    /// The starting configuration.
    pub start: EngineConfig,
    /// Where the derived mixes and every run's files go.
    pub work: PathBuf,
    /// What runs beside the live sessions.
    pub batch: BatchSide,
}

impl LiveCell for ProcessCells {
    fn measure(
        &mut self,
        engine: Engine,
        sessions: u32,
        run: RunSpec,
    ) -> Result<Measurement, CellError> {
        let mix = mix_for(
            &self.template,
            &self.template_dir,
            engine,
            sessions,
            self.batch,
        )?;
        let dir = self.work.join("mixes");
        let path = dir.join(format!("{}-{sessions}.json", engine.name()));
        let text = serde_json::to_string_pretty(&mix).map_err(std::io::Error::from);
        std::fs::create_dir_all(&dir)
            .and_then(|()| text.and_then(|t| std::fs::write(&path, t)))
            .map_err(|source| CellError::Write {
                path: path.display().to_string(),
                source,
            })?;
        let mut cell = ProcessEvaluator::new(
            self.runner.clone(),
            self.runner_args.clone(),
            path,
            self.work.join("runs").join(engine.name()),
        );
        let m = cell.measure(&candidate(&self.start, engine, sessions), run)?;
        check_batch_ran(&m, self.batch).map_err(CellError::Invalid)?;
        Ok(m)
    }
}

/// The p95 bound of each client-side lag row, from `kind=ms` pairs.
///
/// # Errors
///
/// A message naming the pair that is not `kind=ms` with a positive number.
pub(crate) fn lag_bounds<S: AsRef<str>>(pairs: &[S]) -> Result<BTreeMap<String, f64>, String> {
    pairs
        .iter()
        .map(|pair| {
            let pair = pair.as_ref();
            let (kind, ms) = pair
                .split_once('=')
                .ok_or_else(|| format!("`{pair}` is not <event type>=<ms>"))?;
            match ms.parse::<f64>() {
                Ok(ms) if ms.is_finite() && ms > 0.0 => Ok((lag_key(kind), ms)),
                _ => Err(format!("`{pair}`: {ms} is not a positive number of ms")),
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use super::*;
    use crate::tune::constraints::Violation;
    use crate::tune::measure::{CELL_SCHEMA, LiveP95};
    use crate::tune::testing::base_config;

    const TEMPLATE: &str = r#"{"schema":"ot-load-mix/v1","name":"cap","seed":3,
      "batch":{"arrival":{"kind":"closed_loop","clients":2},"source":{"kind":"scratch_path"},
        "class":"bulk","asr":{"family":"auto","language":"en"},
        "corpora":[{"manifest":"batch.json","root":"/r"}]},
      "live":[{"engine":"auto","sessions":4,"stagger_s":2.5,
        "corpus":{"manifest":"live.json","root":"/r"}}]}"#;

    #[test]
    fn a_candidate_gives_only_the_engine_under_test_slots() {
        let mut start = base_config();
        start.live.max_streams = 9;
        start.live.max_redecode_sessions.parakeet = 3;
        let c = candidate(&start, Engine::Whisper, 7);
        assert_eq!(
            (
                c.live.max_streams,
                c.live.max_redecode_sessions.parakeet,
                c.live.max_redecode_sessions.whisper
            ),
            (0, 0, 7)
        );
        assert_eq!(start.live.max_streams, 9, "the start is not edited");
    }

    #[test]
    fn the_mix_keeps_the_batch_side_and_swaps_the_live_side_for_one_engine() {
        let template = LoadMix::from_json(TEMPLATE).unwrap();
        let mix = mix_for(
            &template,
            Path::new("/mixes"),
            Engine::Parakeet,
            12,
            BatchSide::Mix,
        )
        .unwrap();
        assert_eq!(
            mix.batch,
            template.batch.map(|mut b| {
                b.corpora[0].manifest = PathBuf::from("/mixes/batch.json");
                b
            })
        );
        assert_eq!(mix.live.len(), 1);
        let live = &mix.live[0];
        assert_eq!((live.engine.as_str(), live.sessions), ("parakeet", 12));
        assert!((live.stagger_s - 2.5).abs() < f64::EPSILON);
        assert_eq!(live.corpus.manifest, PathBuf::from("/mixes/live.json"));
        assert_eq!(live.corpus.root, PathBuf::from("/r"));
    }

    #[test]
    fn a_mix_without_a_batch_or_a_live_side_is_refused() {
        let mut template = LoadMix::from_json(TEMPLATE).unwrap();
        template.live.clear();
        assert!(matches!(
            mix_for(
                &template,
                Path::new("."),
                Engine::Whisper,
                1,
                BatchSide::Mix
            ),
            Err(MixError::NoLive)
        ));
        let mut template = LoadMix::from_json(TEMPLATE).unwrap();
        template.batch = None;
        assert!(matches!(
            mix_for(
                &template,
                Path::new("."),
                Engine::Whisper,
                1,
                BatchSide::Mix
            ),
            Err(MixError::NoBatch)
        ));
    }

    fn bounds() -> Bounds {
        Bounds {
            constraints: Constraints {
                live_p95_ms: BTreeMap::from([("live.streaming.chunk_ms".to_owned(), 150.0)]),
                min_headroom: 0.08,
            },
            vram_budget_mb: 10_000,
        }
    }

    fn measurement(sessions: u32, chunk_p95_ms: f64) -> Measurement {
        Measurement {
            schema: CELL_SCHEMA.to_owned(),
            audio_s_per_s: 100.0,
            live_sessions: sessions,
            live: BTreeMap::from([(
                "live.streaming.chunk_ms".to_owned(),
                LiveP95 {
                    p95_ms: chunk_p95_ms,
                    n: 500,
                },
            )]),
            vram_peak_mb: 8_000,
            oom_events: 0,
            resource_exhausted: 0,
            batch_refusals: 0,
        }
    }

    #[test]
    fn a_count_is_kept_only_when_every_bound_holds_and_every_session_was_held() {
        assert_eq!(judge(&bounds(), &measurement(8, 149.0), 8), Verdict::Kept);
        let late = judge(&bounds(), &measurement(8, 151.0), 8);
        let Verdict::Broke { reasons } = late else {
            panic!("a p95 over its bound must break");
        };
        assert_eq!(
            reasons,
            [Violation::LiveP95 {
                key: "live.streaming.chunk_ms".into(),
                observed_ms: 151.0,
                bound_ms: 150.0
            }
            .to_string()]
        );
        let Verdict::Broke { reasons } = judge(&bounds(), &measurement(6, 100.0), 8) else {
            panic!("two refused sessions must break");
        };
        assert_eq!(reasons, ["only 6 of 8 sessions were held"]);
    }

    /// Recorded on the RTX 3080 Ti (profile `rtx3080ti-12g`, budget 11908 MiB) on 2026-12-08:
    /// Parakeet re-decode at 64 sessions beside the g5 batch mix. The sessions the GPU could not
    /// keep up with stopped sending partials and sent `degraded` instead (314 events), so the
    /// partials that still arrived stayed under the 1500 ms bound while finals trailed by 36 s.
    #[test]
    fn a_count_with_a_degraded_session_breaks_even_when_the_partials_that_came_are_in_bound() {
        let bounds = Bounds {
            constraints: Constraints {
                live_p95_ms: BTreeMap::from([(lag_key("partial"), 1500.0)]),
                min_headroom: 0.08,
            },
            vram_budget_mb: 11_908,
        };
        let row = |p95_ms, n| LiveP95 { p95_ms, n };
        let mut m = Measurement {
            schema: CELL_SCHEMA.to_owned(),
            audio_s_per_s: 255.567,
            live_sessions: 64,
            live: BTreeMap::from([
                (lag_key("partial"), row(1160.0, 62)),
                (lag_key("final"), row(35_848.0, 955)),
                (lag_key("degraded"), row(6529.0, 314)),
            ]),
            vram_peak_mb: 10_326,
            oom_events: 0,
            resource_exhausted: 0,
            batch_refusals: 0,
        };
        let Verdict::Broke { reasons } = judge(&bounds, &m, 64) else {
            panic!("a count whose sessions fell behind must break");
        };
        assert_eq!(
            reasons,
            ["314 degraded event(s): a session fell behind and lost part of its live service"]
        );
        // The same count with no session degraded keeps its partial bound.
        m.live.remove(&lag_key("degraded"));
        assert_eq!(judge(&bounds, &m, 64), Verdict::Kept);
        m.live.insert(lag_key("degraded"), row(0.0, 0));
        assert_eq!(judge(&bounds, &m, 64), Verdict::Kept);
    }

    #[test]
    fn a_row_that_was_never_observed_breaks_the_count_instead_of_passing_it() {
        let mut m = measurement(8, 10.0);
        m.live.clear();
        assert!(matches!(judge(&bounds(), &m, 8), Verdict::Broke { .. }));
    }

    #[test]
    fn an_alone_cell_drops_the_batch_side_and_needs_none() {
        let template = LoadMix::from_json(TEMPLATE).unwrap();
        let mix = mix_for(
            &template,
            Path::new("/m"),
            Engine::Parakeet,
            2,
            BatchSide::None,
        )
        .unwrap();
        assert!(mix.batch.is_none());
        assert_eq!(mix.live[0].sessions, 2);
        let mut template = LoadMix::from_json(TEMPLATE).unwrap();
        template.batch = None;
        assert!(
            mix_for(
                &template,
                Path::new("."),
                Engine::Whisper,
                1,
                BatchSide::None
            )
            .is_ok()
        );
    }

    #[test]
    fn batch_refusals_are_reported_but_only_live_refusals_break_a_count() {
        let mut m = measurement(8, 100.0);
        m.resource_exhausted = 5;
        m.batch_refusals = 5;
        assert_eq!(judge(&bounds(), &m, 8), Verdict::Kept);
        m.resource_exhausted = 7;
        let Verdict::Broke { reasons } = judge(&bounds(), &m, 8) else {
            panic!("a refused live session must break");
        };
        assert_eq!(
            reasons,
            ["2 live session(s) refused (RESOURCE_EXHAUSTED or busy)"]
        );
    }

    #[test]
    fn a_cell_whose_batch_side_did_nothing_is_invalid_not_a_count() {
        let mut m = measurement(8, 100.0);
        assert!(check_batch_ran(&m, BatchSide::Mix).is_ok());
        m.audio_s_per_s = 0.0;
        assert!(check_batch_ran(&m, BatchSide::Mix).is_err());
        assert!(
            check_batch_ran(&m, BatchSide::None).is_ok(),
            "an alone cell has no batch"
        );
    }

    #[test]
    fn lag_bounds_are_event_type_equals_milliseconds() {
        assert_eq!(
            lag_bounds(&["partial=700", "final=1200"]).unwrap(),
            BTreeMap::from([
                ("live.client.final_lag_ms".to_owned(), 1200.0),
                ("live.client.partial_transit_ms".to_owned(), 700.0),
            ])
        );
        assert!(lag_bounds(&["partial"]).is_err());
        assert!(lag_bounds(&["partial=0"]).is_err());
        assert!(lag_bounds(&["partial=fast"]).is_err());
    }
}
