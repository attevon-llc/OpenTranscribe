//! Playing a plan: one task per session, paced by [`crate::client`], every line they log handed
//! to the sinks (the `ot-live-run/v1` file, the lag histograms of the load generator).
//!
//! `ot-live-sim run` and `ot-engine-bench load run` both play sessions through [`play_plan`];
//! neither has a pacer or a session loop of its own.

use std::time::Duration;

use tokio::sync::mpsc;

use crate::client::{Audio, Config, RunClock, run_session};
use crate::load::hist::LatencyHist;
use crate::mint;
use crate::report::{Lateness, Line, Recorder, SCHEMA};
use crate::schedule::{Plan, SessionPlan};

/// The log queue: a slow sink slows the writer task, not the pacers (they `send` and a full
/// queue only delays the one task that is behind).
const LOG_QUEUE: usize = 8192;

/// Where a session's URL and token come from.
#[derive(Clone)]
pub enum Source {
    /// A token signed with a test key, for the engine at `ws_url`.
    Local {
        /// The signing key (the engine holds the public half).
        key: Box<ed25519_dalek::SigningKey>,
        /// `ws://host:port/v1/live` of the engine.
        ws_url: String,
        /// The engine's `live.engine_name`, which the token's `eng` must equal.
        engine_name: String,
    },
    /// A session opened through the application's API.
    Api {
        /// Application URL.
        api_url: String,
        /// The `Cookie` header value of a logged-in test user.
        cookie: String,
    },
}

/// Prints the URLs only: the signing key and the session cookie are credentials.
impl std::fmt::Debug for Source {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Local { ws_url, .. } => f
                .debug_struct("Local")
                .field("ws_url", ws_url)
                .finish_non_exhaustive(),
            Self::Api { api_url, .. } => f
                .debug_struct("Api")
                .field("api_url", api_url)
                .finish_non_exhaustive(),
        }
    }
}

/// How sessions get their URL and token.
#[derive(Debug, Clone)]
pub struct Minter {
    /// The source.
    pub source: Source,
    /// Language requested.
    pub language: String,
    /// The `Origin` the handshake sends; `None` derives it from the socket URL.
    pub origin: Option<String>,
}

impl Minter {
    /// `(ws url, token)` for one session.
    ///
    /// # Errors
    ///
    /// The API's refusal, or why it cannot be reached.
    pub(crate) async fn mint(&self, s: &SessionPlan) -> Result<(String, String), mint::MintError> {
        match &self.source {
            Source::Local {
                key,
                ws_url,
                engine_name,
            } => {
                let sid = format!("sim-{}", s.index);
                let session = mint::LocalSession {
                    sid: &sid,
                    engine_name,
                    engine: &s.engine,
                    language: &self.language,
                };
                let token = mint::mint_local(key, &session, mint::now_unix_s());
                Ok((ws_url.clone(), token))
            }
            Source::Api { api_url, cookie } => {
                let made = mint::mint_api(api_url, cookie, &self.language, &s.engine).await?;
                Ok((made.ws_url, made.token))
            }
        }
    }
}

/// What a run plays and how.
#[derive(Debug, Clone, Copy)]
pub struct Options {
    /// Frame length, milliseconds.
    pub frame_ms: u32,
    /// Play only this many seconds of each session (smoke runs, bounded load runs).
    pub max_seconds: Option<f64>,
}

/// Receives every line the sessions log, in arrival order, on one task.
pub trait LineSink: Send {
    /// One line.
    ///
    /// # Errors
    ///
    /// A sink that cannot take lines any more; the writer stops feeding it.
    fn accept(&mut self, line: &Line) -> std::io::Result<()>;

    /// Called once after the last line, with the run's end time (µs since its zero).
    ///
    /// # Errors
    ///
    /// The sink's I/O error.
    fn finish(&mut self, _end_us: u64) -> std::io::Result<()> {
        Ok(())
    }
}

/// The `ot-live-run/v1` file of [`crate::report`]: the header first, the end line last.
#[derive(Debug)]
pub struct RunLog<W: std::io::Write + Send> {
    recorder: Recorder<W>,
    /// `us - due` of every frame, for the end line.
    lateness: LatencyHist,
}

impl RunLog<std::io::BufWriter<std::fs::File>> {
    /// Creates `path` and writes the run header for `plan`.
    ///
    /// # Errors
    ///
    /// A message naming the file that could not be created or written.
    pub fn create(path: &std::path::Path, plan: &Plan, clock: RunClock) -> Result<Self, String> {
        let file = std::fs::File::create(path).map_err(|e| format!("{}: {e}", path.display()))?;
        let mut recorder = Recorder::new(std::io::BufWriter::new(file));
        recorder
            .write(&Line::Run {
                schema: SCHEMA,
                started_unix_us: clock.started_unix_us,
                plan: serde_json::to_value(plan).map_err(|e| e.to_string())?,
            })
            .map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Self::over(recorder))
    }
}

impl<W: std::io::Write + Send> RunLog<W> {
    /// A log over `recorder`, its header already written.
    pub(crate) fn over(recorder: Recorder<W>) -> Self {
        Self {
            recorder,
            lateness: LatencyHist::new(),
        }
    }

    /// How late the frames so far were sent; `None` before the first.
    #[must_use]
    pub(crate) fn lateness(&self) -> Option<Lateness> {
        self.lateness.summary().map(|h| Lateness {
            frames: h.count,
            p50_ms: h.p50_ms,
            p99_ms: h.p99_ms,
            max_ms: h.max_ms,
        })
    }
}

impl<W: std::io::Write + Send> LineSink for RunLog<W> {
    fn accept(&mut self, line: &Line) -> std::io::Result<()> {
        if let Line::Frame { due, us, .. } = line {
            self.lateness
                .record(Duration::from_micros(us.saturating_sub(*due)));
        }
        self.recorder.write(line)
    }

    fn finish(&mut self, end_us: u64) -> std::io::Result<()> {
        let lateness = self.lateness();
        self.recorder.write(&Line::End {
            us: end_us,
            lateness,
        })?;
        self.recorder.flush()
    }
}

/// Why a session did not play.
enum Failure {
    /// The application refused it at the user's session cap: the run cannot be the one planned.
    Capped(String),
    /// Anything else; the other sessions play on.
    Failed(String),
}

async fn session(
    s: SessionPlan,
    minter: Minter,
    run: (RunClock, mpsc::Sender<Line>),
    opts: Options,
) -> Result<(), Failure> {
    tokio::time::sleep(Duration::from_secs_f64(s.start_delay_s)).await;
    let audio = Audio::from_wav(&s.audio, s.audio_offset_s, opts.max_seconds)
        .map_err(|e| Failure::Failed(e.to_string()))?;
    let (ws_url, token) = minter.mint(&s).await.map_err(|e| match e {
        mint::MintError::SessionCap(_) => Failure::Capped(e.to_string()),
        other => Failure::Failed(other.to_string()),
    })?;
    let cfg = Config {
        session: s.index,
        ws_url,
        token,
        language: minter.language,
        engine: s.engine,
        frame_ms: opts.frame_ms,
        origin: minter.origin,
    };
    run_session(&cfg, &audio, run.0, run.1)
        .await
        .map(|_| ())
        .map_err(|e| Failure::Failed(format!("session {}: {e}", s.index)))
}

/// What went wrong in a run.
#[derive(Debug, Default, PartialEq, Eq, thiserror::Error)]
#[error("{}", self.message())]
pub struct PlayError {
    /// Set when the application refused a session at the user's session cap: the run was
    /// stopped, as it could not be the one planned.
    pub capped: Option<String>,
    /// One message per session that failed.
    pub sessions: Vec<String>,
    /// One message per sink that broke.
    pub sinks: Vec<String>,
}

impl PlayError {
    fn message(&self) -> String {
        let mut parts = Vec::new();
        parts.extend(self.capped.iter().cloned());
        if !self.sessions.is_empty() {
            parts.push(format!(
                "{} session(s) failed: {}",
                self.sessions.len(),
                self.sessions.join("; ")
            ));
        }
        parts.extend(self.sinks.iter().cloned());
        parts.join("; ")
    }
}

/// Plays every session of `plan` in real time. Every line goes to every sink; a sink that fails
/// is dropped, the others keep their lines.
///
/// A session the application refuses at the user's session cap stops the whole run at once
/// (the sessions already playing are cancelled): fewer sessions than planned would be measured
/// and reported as if they were the plan.
///
/// # Errors
///
/// [`PlayError`] naming the sessions that failed and the sinks that broke, after all of them
/// finished; with [`PlayError::capped`] set when the run was stopped at the cap.
pub async fn play_plan(
    plan: Plan,
    minter: &Minter,
    opts: Options,
    clock: RunClock,
    mut sinks: Vec<Box<dyn LineSink>>,
) -> Result<(), PlayError> {
    let (tx, mut rx) = mpsc::channel::<Line>(LOG_QUEUE);
    let writer = tokio::task::spawn_blocking(move || {
        let mut errors = Vec::new();
        while let Some(line) = rx.blocking_recv() {
            sinks.retain_mut(|sink| match sink.accept(&line) {
                Ok(()) => true,
                Err(e) => {
                    errors.push(format!("log: {e}"));
                    false
                }
            });
        }
        for sink in &mut sinks {
            if let Err(e) = sink.finish(clock.us()) {
                errors.push(format!("log: {e}"));
            }
        }
        errors
    });
    let planned = plan.sessions.len();
    let mut sessions = tokio::task::JoinSet::new();
    for s in plan.sessions {
        sessions.spawn(session(s, minter.clone(), (clock, tx.clone()), opts));
    }
    drop(tx);
    let mut error = PlayError::default();
    while let Some(done) = sessions.join_next().await {
        match done {
            Ok(Ok(())) => {}
            Ok(Err(Failure::Capped(e))) => {
                if error.capped.is_none() {
                    sessions.abort_all();
                    error.capped = Some(format!(
                        "the run was stopped: it plans {planned} live sessions at once and {e}"
                    ));
                }
            }
            Ok(Err(Failure::Failed(e))) => error.sessions.push(e),
            Err(e) if e.is_cancelled() && error.capped.is_some() => {}
            Err(e) => error.sessions.push(e.to_string()),
        }
    }
    match writer.await {
        Ok(errors) => error.sinks = errors,
        Err(e) => error.sinks.push(e.to_string()),
    }
    if error == PlayError::default() {
        Ok(())
    } else {
        Err(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_end_line_says_how_late_the_frames_left() {
        let mut log = RunLog::over(Recorder::new(Vec::new()));
        for (n, late_us) in [0_u64, 1_000, 2_000, 30_000].into_iter().enumerate() {
            let due = 40_000 * (n as u64 + 1);
            log.accept(&Line::Frame {
                s: 0,
                n: n as u64,
                fs: 640 * n as u64,
                due,
                us: due + late_us,
            })
            .unwrap();
        }
        log.finish(200_000).unwrap();
        let out = String::from_utf8(log.recorder.finish().unwrap()).unwrap();
        let end: serde_json::Value = serde_json::from_str(out.lines().last().unwrap()).unwrap();
        assert_eq!(end["k"], "end");
        assert_eq!(end["lateness"]["frames"], 4);
        let max = end["lateness"]["max_ms"].as_f64().unwrap();
        assert!((max - 30.0).abs() < 0.1, "{end}");
        let p50 = end["lateness"]["p50_ms"].as_f64().unwrap();
        assert!((0.9..=2.1).contains(&p50), "{end}");
    }
}
