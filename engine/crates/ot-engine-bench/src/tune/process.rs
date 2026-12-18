//! The evaluator the sweeps use: one cell-runner process per run.
//!
//! This is how Triton's Model Analyzer works too: it launches the server for each candidate and
//! drives it with a separate load tool, rather than linking either. The runner is called as
//!
//! ```text
//! <runner> [fixed args..] --config <engine.toml> --mix <mix.json> --seconds <n> --out <file>
//! ```
//!
//! and must start an engine on the card with `engine.toml` as its operator file (the file holds
//! the whole effective configuration), play the load mix for `--seconds`, stop the engine
//! gracefully, and write an `ot-tune-cell/v1` document to `--out`. It exits 0 for every outcome
//! the engine itself produced, an out-of-memory one included (those are measurements); a
//! non-zero exit means the harness broke and the tuner stops.
//!
//! A runner that overruns its limit gets SIGTERM, never SIGKILL: it holds a CUDA context, and a
//! context that dies under SIGKILL can wedge the card.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use ot_engine_config::EngineConfig;
use rustix::process::{Pid, Signal, kill_process};

use super::measure::{CellEvaluator, EvalError, Measurement, RunSpec};

/// How often the runner is polled while it works.
const POLL: Duration = Duration::from_millis(250);

/// Starts one cell-runner process per run.
#[derive(Debug, Clone)]
pub(crate) struct ProcessEvaluator {
    runner: PathBuf,
    fixed_args: Vec<OsString>,
    mix: PathBuf,
    work: PathBuf,
    /// Allowed beyond `3 * seconds` (engine start, model load, drain) before SIGTERM.
    slack: Duration,
    /// How long the runner gets to exit after SIGTERM before the tuner gives up on it.
    grace: Duration,
}

impl ProcessEvaluator {
    /// An evaluator for `runner` playing `mix`, keeping each run's files under `work`.
    #[must_use]
    pub(crate) fn new(
        runner: PathBuf,
        fixed_args: Vec<OsString>,
        mix: PathBuf,
        work: PathBuf,
    ) -> Self {
        Self {
            runner,
            fixed_args,
            mix,
            work,
            slack: Duration::from_secs(600),
            grace: Duration::from_secs(120),
        }
    }

    /// Replace the time allowed beyond `3 * seconds`, and the grace after SIGTERM.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn with_limits(mut self, slack: Duration, grace: Duration) -> Self {
        self.slack = slack;
        self.grace = grace;
        self
    }

    fn run_dir(&self, config: &EngineConfig, run: RunSpec) -> PathBuf {
        let sha = ot_engine_config::sha256(config);
        self.work
            .join(format!("{}-{}s-r{}", &sha[..16], run.seconds, run.repeat))
    }
}

impl CellEvaluator for ProcessEvaluator {
    fn measure(&mut self, config: &EngineConfig, run: RunSpec) -> Result<Measurement, EvalError> {
        let dir = self.run_dir(config, run);
        std::fs::create_dir_all(&dir)?;
        let engine_toml = dir.join("engine.toml");
        let out = dir.join("measurement.json");
        let log = dir.join("runner.log");
        std::fs::write(&engine_toml, ot_engine_config::canonical(config))?;
        let log_file = std::fs::File::create(&log)?;
        let child = Command::new(&self.runner)
            .args(&self.fixed_args)
            .arg("--config")
            .arg(&engine_toml)
            .arg("--mix")
            .arg(&self.mix)
            .arg("--seconds")
            .arg(run.seconds.to_string())
            .arg("--out")
            .arg(&out)
            .stdin(Stdio::null())
            .stdout(log_file.try_clone()?)
            .stderr(log_file)
            .spawn()?;
        let limit = Duration::from_secs(run.seconds * 3) + self.slack;
        wait(child, limit, self.grace, &log)?;
        Ok(Measurement::from_json(&std::fs::read_to_string(&out)?)?)
    }
}

/// Wait for the runner; past `limit` ask it to stop with SIGTERM and wait `grace` more.
fn wait(
    mut child: std::process::Child,
    limit: Duration,
    grace: Duration,
    log: &Path,
) -> Result<(), EvalError> {
    let shown = log.display().to_string();
    let started = Instant::now();
    let mut terminated: Option<Instant> = None;
    loop {
        if let Some(status) = child.try_wait()? {
            if terminated.is_some() {
                return Err(EvalError::Timeout {
                    limit_s: limit.as_secs(),
                    log: shown,
                });
            }
            return if status.success() {
                Ok(())
            } else {
                Err(EvalError::Runner {
                    status: status.to_string(),
                    log: shown,
                })
            };
        }
        match terminated {
            None if started.elapsed() >= limit => {
                terminate(&child)?;
                terminated = Some(Instant::now());
            }
            Some(at) if at.elapsed() >= grace => {
                // Still running after SIGTERM and the grace: it is left to the operator, never
                // killed (it may hold a CUDA context), and the run is reported as timed out.
                return Err(EvalError::Timeout {
                    limit_s: limit.as_secs(),
                    log: shown,
                });
            }
            _ => std::thread::sleep(POLL),
        }
    }
}

fn terminate(child: &std::process::Child) -> Result<(), EvalError> {
    let pid = i32::try_from(child.id())
        .ok()
        .and_then(Pid::from_raw)
        .ok_or_else(|| std::io::Error::other("runner pid out of range"))?;
    kill_process(pid, Signal::TERM)
        .map_err(|e| std::io::Error::from_raw_os_error(e.raw_os_error()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;

    use super::*;
    use crate::tune::measure::CELL_SCHEMA;
    use crate::tune::testing::base_config;

    const GOOD: &str = r#"{"schema":"ot-tune-cell/v1","audio_s_per_s":321.0,"live_sessions":0,
        "live":{},"vram_peak_mb":9000,"oom_events":0,"resource_exhausted":0}"#;

    /// A runner script that writes `body` and exits `code`; it reads `--out` from its arguments.
    fn runner(dir: &Path, body: &str, code: i32) -> PathBuf {
        let path = dir.join("runner.sh");
        let script = format!(
            "#!/bin/sh\nwhile [ $# -gt 0 ]; do case \"$1\" in --out) out=\"$2\";; esac; shift; done\n\
             printf '%s' '{body}' > \"$out\"\nexit {code}\n"
        );
        std::fs::write(&path, script).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o755)).unwrap();
        path
    }

    fn evaluator(dir: &Path, runner: PathBuf) -> ProcessEvaluator {
        ProcessEvaluator::new(runner, Vec::new(), dir.join("mix.json"), dir.join("work"))
    }

    const RUN: RunSpec = RunSpec {
        seconds: 1,
        repeat: 0,
    };

    #[test]
    fn a_runner_that_writes_a_measurement_is_read() {
        let dir = tempfile::tempdir().unwrap();
        let mut e = evaluator(dir.path(), runner(dir.path(), GOOD, 0));
        let m = e.measure(&base_config(), RUN).unwrap();
        assert_eq!(m.schema, CELL_SCHEMA);
        assert!((m.audio_s_per_s - 321.0).abs() < f64::EPSILON);
    }

    #[test]
    fn the_runner_gets_the_whole_effective_config_as_its_engine_file() {
        let dir = tempfile::tempdir().unwrap();
        let mut e = evaluator(dir.path(), runner(dir.path(), GOOD, 0));
        let config = base_config();
        e.measure(&config, RUN).unwrap();
        let file = e.run_dir(&config, RUN).join("engine.toml");
        assert_eq!(
            std::fs::read_to_string(file).unwrap(),
            ot_engine_config::canonical(&config)
        );
    }

    #[test]
    fn a_failing_runner_stops_the_tuner_instead_of_scoring_the_cell() {
        let dir = tempfile::tempdir().unwrap();
        let mut e = evaluator(dir.path(), runner(dir.path(), GOOD, 3));
        assert!(matches!(
            e.measure(&base_config(), RUN),
            Err(EvalError::Runner { .. })
        ));
    }

    #[test]
    fn a_runner_that_writes_garbage_is_an_error() {
        let dir = tempfile::tempdir().unwrap();
        let mut e = evaluator(dir.path(), runner(dir.path(), "not json", 0));
        assert!(matches!(
            e.measure(&base_config(), RUN),
            Err(EvalError::Measurement(_))
        ));
    }

    #[test]
    fn a_runner_past_its_limit_is_sent_sigterm_and_reported() {
        let dir = tempfile::tempdir().unwrap();
        let sleeper = dir.path().join("sleeper.sh");
        std::fs::write(&sleeper, "#!/bin/sh\nexec sleep 30\n").unwrap();
        std::fs::set_permissions(&sleeper, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mut e =
            evaluator(dir.path(), sleeper).with_limits(Duration::ZERO, Duration::from_secs(10));
        let started = Instant::now();
        let err = e.measure(
            &base_config(),
            RunSpec {
                seconds: 0,
                repeat: 0,
            },
        );
        assert!(matches!(err, Err(EvalError::Timeout { .. })), "{err:?}");
        assert!(
            started.elapsed() < Duration::from_secs(10),
            "SIGTERM ended the sleeper"
        );
    }
}
