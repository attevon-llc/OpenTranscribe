//! `ot-engine-bench live-capacity`: find, for each live engine, the highest session count the card
//! keeps within the latency bounds while batch jobs run beside it, and write the slots.
//!
//! ```text
//! ot-engine-bench live-capacity --profile rtx3080ti-12g --mix mix.json --vram nvml:1 \
//!     --out runs/capacity --write-tune live-capacity.toml
//! ```
//!
//! Each count is played by the cell runner (`ot-engine-bench cell`), one engine start per run, so
//! a candidate is a real engine on the real card. Exit codes: 0 done, 1 a run or a file failed, 2
//! bad input, 3 an engine could not keep even one session within the bounds.
//!
//! The result document and the `--write-tune` file are written whenever an engine was measured:
//! an engine that kept no session is written as 0 slots with the bound that broke (exit 3), and a
//! run that fails keeps the engines measured before it (exit 1).

use std::ffi::OsString;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use clap::Args;
use ot_engine_config::{EngineConfig, LiveConfig, LoadInputs, MapEnv, load};

use super::engine::Engine;
use super::knee::{self, Verdict};
use super::report::{EngineResult, REPORT_SCHEMA, Report, tune_file};
use super::trial::{
    BatchSide, Bounds, CellError, LiveCell, ProcessCells, judge, lag_bounds, lag_key,
};
use crate::load::mix::LoadMix;
use crate::tune::constraints::Constraints;
use crate::tune::measure::RunSpec;

/// Arguments of `live-capacity`.
#[derive(Debug, Clone, Args)]
pub struct CapacityArgs {
    /// The shipped profile the card runs (`rtx3080ti-12g`, `a6000-48g`, ...).
    #[arg(long)]
    profile: String,
    /// An operator file layered over the profile (the engine's binds, secret file, models).
    #[arg(long)]
    operator_file: Option<PathBuf>,
    /// The `ot-load-mix/v1` file: the batch background and the recordings the live sessions replay.
    #[arg(long)]
    mix: PathBuf,
    /// Where the result document and every run's files go.
    #[arg(long)]
    out: PathBuf,
    /// Where the operator file with the measured slots goes.
    #[arg(long)]
    write_tune: Option<PathBuf>,
    /// The engines to measure.
    #[arg(long, value_enum, value_delimiter = ',', default_values_t = Engine::ALL)]
    engines: Vec<Engine>,
    /// The most sessions of one engine to try (the ceiling of the search).
    #[arg(long, default_value_t = 64, value_parser = clap::value_parser!(u32).range(1..=1024))]
    max_sessions: u32,
    /// Length of one run, seconds; longer than the stagger plus a few utterances.
    #[arg(long, default_value_t = 180)]
    seconds: u64,
    /// Runs per count; a count is kept only when every run keeps every bound.
    #[arg(long, default_value_t = 2, value_parser = clap::value_parser!(u32).range(1..))]
    runs: u32,
    /// The thresholds file the latency bounds are read from.
    #[arg(
        long,
        default_value = "docs/results/benchmark-corpus/parity_thresholds.json"
    )]
    thresholds: PathBuf,
    /// A further server-side row whose p95 must hold; repeatable.
    #[arg(long = "live-key")]
    live_keys: Vec<String>,
    /// A p95 bound, ms, on the lag of events of one type at the client (`partial=700`); repeatable,
    /// and applied to every engine measured. A `partial`'s lag is its transit after the audio
    /// arrived (`live.client.partial_transit_ms`). The default holds it to `live.redecode.hop_ms`
    /// plus `live.redecode.partial_lag_slack_ms` (1500 ms) for the re-decode engines and does not
    /// bound it for the streaming engine, whose words are judged on the engine's own rows.
    #[arg(long = "lag-bound")]
    lag_bounds: Vec<String>,
    /// What runs beside the live sessions: the mix's batch side, or none for alone cells (the
    /// per-stage budget of an engine on an idle card; their counts are not a capacity).
    #[arg(long, value_enum, default_value_t = BatchSide::Mix)]
    batch: BatchSide,
    /// The cell runner; default: this binary's `cell` command.
    #[arg(long)]
    cell_runner: Option<PathBuf>,
    /// A fixed argument for the cell runner; repeatable (the live token flags, for one).
    #[arg(long = "cell-arg", allow_hyphen_values = true)]
    cell_args: Vec<OsString>,
    /// The card whose memory is sampled, `nvml:<index>` or `file:<path>`; for the default runner.
    #[arg(long, required_unless_present = "cell_runner")]
    vram: Option<String>,
    /// The engine binary the default runner starts.
    #[arg(long, default_value = "ot-engine")]
    engine_bin: PathBuf,
}

/// Why a run could not finish, with the exit code it maps to.
#[derive(Debug, thiserror::Error)]
enum Failure {
    #[error("{0}")]
    Input(String),
    #[error("{0}")]
    Io(String),
    #[error("{0}")]
    NoCapacity(String),
}

impl Failure {
    const fn code(&self) -> u8 {
        match self {
            Self::Io(_) => 1,
            Self::Input(_) => 2,
            Self::NoCapacity(_) => 3,
        }
    }
}

fn input(what: &str, e: impl std::fmt::Display) -> Failure {
    Failure::Input(format!("{what}: {e}"))
}

fn io(path: &Path, e: impl std::fmt::Display) -> Failure {
    Failure::Io(format!("{}: {e}", path.display()))
}

/// Run `live-capacity`.
pub fn run(args: &CapacityArgs, out: &mut dyn Write, err: &mut dyn Write) -> ExitCode {
    match absolute_paths(args).and_then(|args| capacity(&args, out)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(failure) => {
            let _ = writeln!(err, "live-capacity: {failure}");
            ExitCode::from(failure.code())
        }
    }
}

fn absolute(path: &Path) -> Result<PathBuf, Failure> {
    std::path::absolute(path).map_err(|e| io(path, e))
}

/// A program named by path is made absolute; a bare name stays one, for the `PATH` lookup.
fn absolute_program(path: &Path) -> Result<PathBuf, Failure> {
    if path.components().count() > 1 {
        absolute(path)
    } else {
        Ok(path.to_path_buf())
    }
}

/// `args` with every path resolved against the working directory of this process. The derived
/// mixes are written under `--out` and read from there by the cell runner, the engine files are
/// handed to engines that may run elsewhere (a container wrapper), and none of them may mean a
/// different place than the one the operator typed.
fn absolute_paths(args: &CapacityArgs) -> Result<CapacityArgs, Failure> {
    let mut a = args.clone();
    a.mix = absolute(&args.mix)?;
    a.out = absolute(&args.out)?;
    a.thresholds = absolute(&args.thresholds)?;
    a.operator_file = args.operator_file.as_deref().map(absolute).transpose()?;
    a.write_tune = args.write_tune.as_deref().map(absolute).transpose()?;
    a.cell_runner = args
        .cell_runner
        .as_deref()
        .map(absolute_program)
        .transpose()?;
    a.engine_bin = absolute_program(&args.engine_bin)?;
    Ok(a)
}

/// How one engine's search is run.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Plan {
    /// The most sessions to try.
    pub ceiling: u32,
    /// Length of one run, seconds.
    pub seconds: u64,
    /// Runs per count.
    pub runs: u32,
}

/// Searches `engine`'s capacity with `cells`.
///
/// # Errors
///
/// [`CellError`] when a count could not be measured.
pub(crate) fn sweep(
    cells: &mut dyn LiveCell,
    engine: Engine,
    bounds: &Bounds,
    plan: Plan,
) -> Result<EngineResult, CellError> {
    let knee = knee::find::<CellError>(plan.ceiling, |sessions| {
        for repeat in 0..plan.runs {
            let run = RunSpec {
                seconds: plan.seconds,
                repeat,
            };
            let verdict = judge(bounds, &cells.measure(engine, sessions, run)?, sessions);
            if verdict != Verdict::Kept {
                return Ok(verdict);
            }
        }
        Ok(Verdict::Kept)
    })?;
    let mut result = EngineResult::new(engine, plan.ceiling, knee);
    result.bounds_ms.clone_from(&bounds.constraints.live_p95_ms);
    Ok(result)
}

/// The thresholds row that bounds the streaming row `key` at `lookahead` encoder frames: the
/// file's plain `live.streaming.*` rows are lookahead-1 (160 ms chunk) figures; another lookahead
/// has its own `live.la<L>.streaming.*` rows. A row of another engine is the same at every
/// lookahead.
#[must_use]
pub(crate) fn bound_row(key: &str, lookahead: u32) -> String {
    match key.strip_prefix("live.streaming.") {
        Some(rest) if lookahead != 1 => format!("live.la{lookahead}.streaming.{rest}"),
        _ => key.to_owned(),
    }
}

/// The bounds `engine` is judged by: its server-side rows (bounded for the streaming lookahead
/// the cells run at), the extra rows asked for, the headroom, and the lag of its events at the
/// client.
fn bounds_for(
    engine: Engine,
    thresholds: &str,
    (extra, lookahead): (&[String], u32),
    lag: &std::collections::BTreeMap<String, f64>,
    vram_budget_mb: u64,
) -> Result<Bounds, Failure> {
    let keys: Vec<&str> = engine
        .server_keys()
        .iter()
        .copied()
        .chain(extra.iter().map(String::as_str))
        .collect();
    let rows: Vec<String> = keys.iter().map(|k| bound_row(k, lookahead)).collect();
    let read =
        Constraints::from_thresholds(thresholds, &rows).map_err(|e| input("thresholds", e))?;
    let mut constraints = Constraints {
        live_p95_ms: keys
            .iter()
            .zip(&rows)
            .map(|(key, row)| ((*key).to_owned(), read.live_p95_ms[row]))
            .collect(),
        ..read
    };
    constraints.live_p95_ms.extend(lag.clone());
    Ok(Bounds {
        constraints,
        vram_budget_mb,
    })
}

/// The client-side lag bounds `engine` is held to: its family's partial bound, then every
/// `--lag-bound`, which wins.
fn lag_for(
    engine: Engine,
    args: &CapacityArgs,
    live: &LiveConfig,
) -> Result<std::collections::BTreeMap<String, f64>, Failure> {
    let mut lag: std::collections::BTreeMap<String, f64> = engine
        .partial_transit_bound_ms(live)
        .map(|ms| (lag_key("partial"), ms))
        .into_iter()
        .collect();
    lag.extend(lag_bounds(&args.lag_bounds).map_err(|e| input("--lag-bound", e))?);
    Ok(lag)
}

fn start_config(args: &CapacityArgs) -> Result<EngineConfig, Failure> {
    let env = MapEnv::new([("OT_ENGINE__GPU__PROFILE", args.profile.as_str())]);
    let loaded = load(&LoadInputs {
        operator_file: args.operator_file.as_deref(),
        env: &env,
        gpu: None,
    })
    .map_err(|e| input("configuration", e))?;
    loaded
        .require_resolved()
        .map_err(|e| input("starting configuration still has pending values", e))?;
    Ok(loaded.config)
}

fn runner(args: &CapacityArgs) -> Result<(PathBuf, Vec<OsString>), Failure> {
    if let Some(runner) = &args.cell_runner {
        return Ok((runner.clone(), args.cell_args.clone()));
    }
    let exe = std::env::current_exe().map_err(|e| Failure::Io(format!("this binary: {e}")))?;
    let mut fixed: Vec<OsString> = vec!["cell".into(), "--engine-bin".into()];
    fixed.push(args.engine_bin.clone().into());
    fixed.push("--vram".into());
    fixed.push(args.vram.clone().unwrap_or_default().into());
    fixed.extend(args.cell_args.iter().cloned());
    Ok((exe, fixed))
}

fn write_file(path: &Path, text: &str) -> Result<(), Failure> {
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir).map_err(|e| io(dir, e))?;
    }
    std::fs::write(path, text).map_err(|e| io(path, e))
}

fn capacity(args: &CapacityArgs, out: &mut dyn Write) -> Result<(), Failure> {
    let thresholds =
        std::fs::read_to_string(&args.thresholds).map_err(|e| input("thresholds", e))?;
    let template = LoadMix::from_file(&args.mix).map_err(|e| input("mix", e))?;
    let start = start_config(args)?;
    let budget = start
        .gpu
        .vram_budget_mb
        .value()
        .copied()
        .ok_or_else(|| Failure::Input("gpu.vram_budget_mb is not resolved".to_owned()))?;
    let (runner, runner_args) = runner(args)?;
    let mut cells = ProcessCells {
        runner,
        runner_args,
        template,
        template_dir: args
            .mix
            .parent()
            .map_or_else(PathBuf::new, Path::to_path_buf),
        start: start.clone(),
        work: args.out.clone(),
        batch: args.batch,
    };
    let plan = Plan {
        ceiling: args.max_sessions,
        seconds: args.seconds,
        runs: args.runs,
    };
    let mut engines = Vec::new();
    let mut failed = None;
    for &engine in &args.engines {
        let lag = lag_for(engine, args, &start.live)?;
        let lookahead = start.live.streaming.lookahead;
        let bounds = bounds_for(
            engine,
            &thresholds,
            (&args.live_keys, lookahead),
            &lag,
            budget,
        )?;
        match sweep(&mut cells, engine, &bounds, plan) {
            Ok(result) => {
                let _ = writeln!(out, "{}", result.summary());
                engines.push(result);
            }
            Err(e) => {
                failed = Some(Failure::Io(e.to_string()));
                break;
            }
        }
    }
    if engines.is_empty() {
        return Err(failed.unwrap_or_else(|| Failure::Input("no engine to measure".to_owned())));
    }
    let report = Report {
        schema: REPORT_SCHEMA,
        profile: args.profile.clone(),
        date: chrono::Utc::now().date_naive().to_string(),
        command: std::env::args().collect::<Vec<_>>().join(" "),
        seconds: args.seconds,
        runs: args.runs,
        engines,
    };
    let json = serde_json::to_string_pretty(&report).map_err(|e| input("report", e))?;
    write_file(&args.out.join("live-capacity.json"), &format!("{json}\n"))?;
    let file = tune_file(&report, &start.live);
    match &args.write_tune {
        Some(path) => {
            write_file(path, &file)?;
            let _ = writeln!(out, "wrote {}", path.display());
        }
        None => {
            let _ = writeln!(out, "{file}");
        }
    }
    if let Some(failure) = failed {
        return Err(failure);
    }
    if let Some(r) = report.engines.iter().find(|r| !r.kept_any()) {
        return Err(Failure::NoCapacity(r.summary()));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use super::*;
    use crate::tune::measure::{CELL_SCHEMA, LiveP95, Measurement};

    /// A card whose chunk p95 grows with the sessions of the streaming engine and which refuses
    /// the sessions past `slots`.
    struct Card {
        knee: u32,
        calls: Vec<(Engine, u32, u32)>,
    }

    impl LiveCell for Card {
        fn measure(
            &mut self,
            engine: Engine,
            sessions: u32,
            run: RunSpec,
        ) -> Result<Measurement, CellError> {
            self.calls.push((engine, sessions, run.repeat));
            let p95 = 20.0 + 5.0 * f64::from(sessions) + if run.repeat == 1 { 1.0 } else { 0.0 };
            Ok(Measurement {
                schema: CELL_SCHEMA.to_owned(),
                audio_s_per_s: 100.0,
                live_sessions: sessions,
                live: BTreeMap::from([(
                    "live.streaming.chunk_ms".to_owned(),
                    LiveP95 {
                        p95_ms: p95,
                        n: 400,
                    },
                )]),
                vram_peak_mb: 5_000,
                oom_events: 0,
                resource_exhausted: u64::from(sessions > self.knee) * 3,
                batch_refusals: 0,
            })
        }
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

    const PLAN: Plan = Plan {
        ceiling: 64,
        seconds: 60,
        runs: 2,
    };

    /// 20 + 5 n <= 150 holds up to 26 sessions at run 0 and 25 at run 1 (+1 ms): the knee is 25
    /// because a count is kept only when every run holds.
    #[test]
    fn the_search_finds_the_knee_where_the_latency_bound_breaks() {
        let mut card = Card {
            knee: 1_000,
            calls: Vec::new(),
        };
        let r = sweep(&mut card, Engine::NvidiaStreaming, &bounds(), PLAN).unwrap();
        assert_eq!((r.kept, r.broke_at), (25, Some(26)));
        assert!(card.calls.iter().all(|c| c.0 == Engine::NvidiaStreaming));
    }

    #[test]
    fn the_search_stops_where_the_engine_refuses_sessions_even_when_latency_is_fine() {
        let mut card = Card {
            knee: 10,
            calls: Vec::new(),
        };
        let r = sweep(&mut card, Engine::NvidiaStreaming, &bounds(), PLAN).unwrap();
        assert_eq!((r.kept, r.broke_at), (10, Some(11)));
    }

    #[test]
    fn a_count_is_not_kept_on_one_good_run() {
        let mut card = Card {
            knee: 1_000,
            calls: Vec::new(),
        };
        sweep(&mut card, Engine::NvidiaStreaming, &bounds(), PLAN).unwrap();
        // 26 sessions hold at run 0 (150 ms) and break at run 1 (151 ms): both runs were played.
        assert!(card.calls.contains(&(Engine::NvidiaStreaming, 26, 0)));
        assert!(card.calls.contains(&(Engine::NvidiaStreaming, 26, 1)));
    }

    const MIX: &str = r#"{"schema":"ot-load-mix/v1","seed":1,
      "batch":{"arrival":{"kind":"closed_loop","clients":1},"source":{"kind":"scratch_path"},
        "class":"bulk","asr":{"family":"auto"},"corpora":[{"manifest":"b.json","root":"/r"}]},
      "live":[{"engine":"auto","sessions":1,"stagger_s":1,"corpus":{"manifest":"l.json","root":"/r"}}]}"#;

    /// A cell runner that reads the slots from the engine file it is given and reports a chunk
    /// p95 of `20 + 5 * slots` ms, as a card whose latency grows with its sessions.
    fn runner(dir: &Path, p95_expr: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let path = dir.join("runner.sh");
        let script = format!(
            "#!/bin/sh\nwhile [ $# -gt 0 ]; do case \"$1\" in --out) out=\"$2\";; --config) cfg=\"$2\";; esac; shift; done\n\
             n=$(sed -n 's/^max_streams = //p' \"$cfg\")\n\
             p=$(({p95_expr}))\n\
             printf '{{\"schema\":\"ot-tune-cell/v1\",\"audio_s_per_s\":100.0,\"live_sessions\":%s,\"live\":{{\"live.streaming.chunk_ms\":{{\"p95_ms\":%s.0,\"n\":99}},\"live.streaming.first_word_ms\":{{\"p95_ms\":300.0,\"n\":99}}}},\"vram_peak_mb\":5000,\"oom_events\":0,\"resource_exhausted\":0}}' \"$n\" \"$p\" > \"$out\"\n"
        );
        std::fs::write(&path, script).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
        path
    }

    fn args(dir: &Path, runner: PathBuf) -> CapacityArgs {
        std::fs::write(dir.join("mix.json"), MIX).unwrap();
        CapacityArgs {
            profile: "rtx3080ti-12g".to_owned(),
            operator_file: None,
            mix: dir.join("mix.json"),
            out: dir.join("out"),
            write_tune: Some(dir.join("live-capacity.toml")),
            engines: vec![Engine::NvidiaStreaming],
            max_sessions: 64,
            seconds: 1,
            runs: 1,
            thresholds: Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../../docs/results/benchmark-corpus/parity_thresholds.json"),
            live_keys: Vec::new(),
            lag_bounds: Vec::new(),
            batch: BatchSide::Mix,
            cell_runner: Some(runner),
            cell_args: Vec::new(),
            vram: None,
            engine_bin: PathBuf::from("ot-engine"),
        }
    }

    #[test]
    fn a_whole_run_plays_the_cell_runner_and_writes_the_slots_it_found() {
        let dir = tempfile::tempdir().unwrap();
        let a = args(dir.path(), runner(dir.path(), "20 + 5 * n"));
        let mut stdout = Vec::new();
        capacity(&a, &mut stdout).unwrap();
        // The shipped lookahead is 6: 20 + 5 n <= 60 (the thresholds file's lookahead-6 chunk
        // bound, not the lookahead-1 150 ms) up to 8 sessions.
        let tuned = ot_engine_config::check_file(&dir.path().join("live-capacity.toml")).unwrap();
        assert_eq!(tuned.config.live.max_streams, 8);
        let report: serde_json::Value = serde_json::from_str(
            &std::fs::read_to_string(dir.path().join("out/live-capacity.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(report["schema"], "ot-live-capacity/v1");
        assert_eq!(report["engines"][0]["kept"], 8);
        assert_eq!(
            report["engines"][0]["bounds_ms"]["live.streaming.first_word_ms"],
            900.0
        );
        assert!(
            String::from_utf8(stdout)
                .unwrap()
                .contains("8 sessions kept")
        );
        // The mix each count was played with: one engine, that many sessions, batch kept.
        let mix =
            LoadMix::from_file(&dir.path().join("out/mixes/nvidia_streaming-8.json")).unwrap();
        assert_eq!(
            (mix.live[0].engine.as_str(), mix.live[0].sessions),
            ("nvidia_streaming", 8)
        );
        assert!(mix.batch.is_some());
    }

    #[test]
    fn an_alone_run_plays_the_engine_with_no_batch_side() {
        let dir = tempfile::tempdir().unwrap();
        let mut a = args(dir.path(), runner(dir.path(), "20 + 5 * n"));
        a.batch = BatchSide::None;
        a.write_tune = None;
        capacity(&a, &mut Vec::new()).unwrap();
        let mix =
            LoadMix::from_file(&dir.path().join("out/mixes/nvidia_streaming-1.json")).unwrap();
        assert!(mix.batch.is_none());
    }

    #[test]
    fn a_streaming_row_is_bounded_by_its_lookahead_s_row() {
        assert_eq!(
            bound_row("live.streaming.chunk_ms", 1),
            "live.streaming.chunk_ms"
        );
        assert_eq!(
            bound_row("live.streaming.first_word_ms", 6),
            "live.la6.streaming.first_word_ms"
        );
        assert_eq!(bound_row("live.diar.label_ms", 6), "live.diar.label_ms");
        let thresholds = std::fs::read_to_string(
            Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../../docs/results/benchmark-corpus/parity_thresholds.json"),
        )
        .unwrap();
        let rows = |la| {
            bounds_for(
                Engine::NvidiaStreaming,
                &thresholds,
                (&[], la),
                &BTreeMap::new(),
                1,
            )
            .unwrap()
            .constraints
            .live_p95_ms
        };
        assert_eq!(rows(1)["live.streaming.chunk_ms"], 150.0);
        assert_eq!(rows(6)["live.streaming.chunk_ms"], 60.0);
        assert_eq!(rows(6)["live.streaming.first_word_ms"], 900.0);
        assert!(
            bounds_for(
                Engine::NvidiaStreaming,
                &thresholds,
                (&[], 13),
                &BTreeMap::new(),
                1
            )
            .is_err(),
            "a lookahead with no bounds is refused, not judged by another's"
        );
    }

    /// A card that cannot keep one session is a measured capacity of 0, not a missing one: the
    /// file says so with the bound that broke, so a profile can be set from it, and the exit code
    /// still says that an engine kept nothing (3).
    #[test]
    fn an_engine_that_breaks_a_bound_at_one_session_is_exit_3_and_writes_0_slots() {
        let dir = tempfile::tempdir().unwrap();
        let a = args(dir.path(), runner(dir.path(), "500"));
        let err = capacity(&a, &mut Vec::new()).unwrap_err();
        assert_eq!(err.code(), 3, "{err}");
        let path = dir.path().join("live-capacity.toml");
        let tuned = ot_engine_config::check_file(&path).unwrap().config.live;
        assert_eq!(tuned.max_streams, 0);
        let text = std::fs::read_to_string(&path).unwrap();
        assert!(
            text.contains("live.streaming.chunk_ms p95 500.0 ms > 60.0 ms"),
            "the binding bound is named: {text}"
        );
        assert!(
            dir.path().join("out/live-capacity.json").is_file(),
            "the evidence is kept"
        );
    }

    /// A runner that fails on a later engine keeps what the earlier engines measured: a run of
    /// hours is not thrown away because its last cell crashed. The exit code still says it failed.
    #[test]
    fn a_runner_that_fails_on_a_later_engine_keeps_the_engines_measured_before_it() {
        let dir = tempfile::tempdir().unwrap();
        let mut a = args(dir.path(), runner(dir.path(), "20 + 5 * n"));
        a.engines = vec![Engine::NvidiaStreaming, Engine::Whisper];
        // The runner fails once the engine file gives whisper its slots.
        let script = std::fs::read_to_string(dir.path().join("runner.sh"))
            .unwrap()
            .replacen(
                "n=$(",
                "grep -q 'whisper = [1-9]' \"$cfg\" && exit 4\nn=$(",
                1,
            );
        std::fs::write(dir.path().join("runner.sh"), script).unwrap();
        let err = capacity(&a, &mut Vec::new()).unwrap_err();
        assert_eq!(err.code(), 1, "{err}");
        let path = dir.path().join("live-capacity.toml");
        let tuned = ot_engine_config::check_file(&path).unwrap().config.live;
        assert_eq!(tuned.max_streams, 8);
        let text = std::fs::read_to_string(&path).unwrap();
        assert!(
            text.contains("live.max_redecode_sessions.whisper: not measured here"),
            "{text}"
        );
        let report: serde_json::Value = serde_json::from_str(
            &std::fs::read_to_string(dir.path().join("out/live-capacity.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(report["engines"].as_array().unwrap().len(), 1);
    }

    /// A partial's client-side lag is transit after its audio arrived, so it is no word bound: a
    /// re-decode engine holds it to `hop_ms` + `partial_lag_slack_ms` (1500 ms at the shipped hop
    /// of 1000), the streaming engine does not bound it (its words are judged on the engine's own
    /// row). A `--lag-bound` names the bound for every engine.
    #[test]
    fn the_partial_transit_bound_is_the_re_decode_cadence_and_none_for_streaming() {
        let dir = tempfile::tempdir().unwrap();
        let mut a = args(dir.path(), runner(dir.path(), "1"));
        let live = start_config(&a).unwrap().live;
        assert_eq!(live.redecode.hop_ms, 1000);
        let key = "live.client.partial_transit_ms";
        let partial =
            |a: &CapacityArgs, engine| lag_for(engine, a, &live).unwrap().get(key).copied();
        assert_eq!(partial(&a, Engine::Parakeet), Some(1500.0));
        assert_eq!(partial(&a, Engine::Whisper), Some(1500.0));
        assert_eq!(partial(&a, Engine::NvidiaStreaming), None);
        a.lag_bounds = vec!["partial=900".to_owned()];
        assert_eq!(partial(&a, Engine::Parakeet), Some(900.0));
        assert_eq!(partial(&a, Engine::NvidiaStreaming), Some(900.0));
    }

    #[test]
    fn a_runner_that_fails_is_a_broken_harness_not_a_count_that_broke() {
        let dir = tempfile::tempdir().unwrap();
        let a = args(dir.path(), runner(dir.path(), "1"));
        std::fs::write(dir.path().join("runner.sh"), "#!/bin/sh\nexit 4\n").unwrap();
        assert_eq!(capacity(&a, &mut Vec::new()).unwrap_err().code(), 1);
    }
}
