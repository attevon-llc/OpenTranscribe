//! The engine process of a cell: started with the candidate's `engine.toml`, waited for until
//! `/readyz`, scraped, and stopped with SIGTERM so it drains and releases its CUDA context.
//!
//! There is no SIGKILL anywhere: a process that does not exit after SIGTERM and its drain is
//! reported, with its pid, and left to the operator (`clippy.toml` bans `Child::kill`; a CUDA
//! context that dies under SIGKILL can wedge the card).

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

use rustix::process::{Pid, Signal, kill_process};

use super::prom::Scrape;

/// How often readiness and exit are polled.
const POLL: Duration = Duration::from_millis(100);
/// Longest one HTTP call to the engine may take.
const HTTP_TIMEOUT: Duration = Duration::from_secs(10);

/// A running engine.
#[derive(Debug)]
pub struct EngineProc {
    child: Child,
    log: PathBuf,
    http: String,
}

impl EngineProc {
    /// Starts `<bin> serve --operator-file <config> <args..>` with its output in `log`;
    /// `http` is the `host:port` its HTTP listener answers on.
    ///
    /// # Errors
    ///
    /// The I/O error of creating the log or starting the process.
    pub fn spawn(
        bin: &Path,
        args: &[OsString],
        config: &Path,
        log: &Path,
        http: String,
    ) -> std::io::Result<Self> {
        let file = std::fs::File::create(log)?;
        let child = Command::new(bin)
            .arg("serve")
            .arg("--operator-file")
            .arg(config)
            .args(args)
            .stdin(Stdio::null())
            .stdout(file.try_clone()?)
            .stderr(file)
            .spawn()?;
        Ok(Self {
            child,
            log: log.to_path_buf(),
            http,
        })
    }

    /// The engine's pid.
    #[must_use]
    pub fn pid(&self) -> u32 {
        self.child.id()
    }

    /// The engine's captured output.
    #[must_use]
    pub fn log(&self) -> &Path {
        &self.log
    }

    fn client() -> Result<reqwest::Client, String> {
        reqwest::Client::builder()
            .timeout(HTTP_TIMEOUT)
            .build()
            .map_err(|e| e.to_string())
    }

    /// Waits until `/readyz` answers 200.
    ///
    /// # Errors
    ///
    /// A message when the engine exits first or `limit` passes.
    pub async fn wait_ready(&mut self, limit: Duration) -> Result<(), String> {
        let client = Self::client()?;
        let url = format!("http://{}/readyz", self.http);
        let started = Instant::now();
        loop {
            if let Some(status) = self.child.try_wait().map_err(|e| e.to_string())? {
                return Err(format!(
                    "the engine exited ({status}) before it was ready; log in {}",
                    self.log.display()
                ));
            }
            if client
                .get(&url)
                .send()
                .await
                .is_ok_and(|r| r.status().is_success())
            {
                return Ok(());
            }
            if started.elapsed() >= limit {
                return Err(format!(
                    "the engine was not ready after {} s; log in {}",
                    limit.as_secs(),
                    self.log.display()
                ));
            }
            tokio::time::sleep(POLL).await;
        }
    }

    /// The engine's `/metrics`.
    ///
    /// # Errors
    ///
    /// A message when the scrape fails.
    pub async fn scrape(&self) -> Result<Scrape, String> {
        let text = Self::client()?
            .get(format!("http://{}/metrics", self.http))
            .send()
            .await
            .and_then(reqwest::Response::error_for_status)
            .map_err(|e| format!("scraping /metrics: {e}"))?
            .text()
            .await
            .map_err(|e| format!("scraping /metrics: {e}"))?;
        Ok(Scrape::parse(&text))
    }

    /// Sends SIGTERM and waits up to `limit` for the engine to exit.
    ///
    /// # Errors
    ///
    /// A message when the signal cannot be sent or the engine is still running after `limit`
    /// (it is then left running: see the module docs).
    pub async fn stop(&mut self, limit: Duration) -> Result<ExitStatus, String> {
        if let Some(status) = self.child.try_wait().map_err(|e| e.to_string())? {
            return Ok(status);
        }
        let pid = i32::try_from(self.child.id())
            .ok()
            .and_then(Pid::from_raw)
            .ok_or("engine pid out of range")?;
        kill_process(pid, Signal::TERM).map_err(|e| format!("SIGTERM to the engine: {e}"))?;
        let started = Instant::now();
        loop {
            if let Some(status) = self.child.try_wait().map_err(|e| e.to_string())? {
                return Ok(status);
            }
            if started.elapsed() >= limit {
                return Err(format!(
                    "the engine (pid {}) was still running {} s after SIGTERM; it is left running \
                     and is never SIGKILLed",
                    self.child.id(),
                    limit.as_secs()
                ));
            }
            tokio::time::sleep(POLL).await;
        }
    }
}

/// Where a client reaches a listener bound to `bind`: a wildcard address means loopback.
#[must_use]
pub fn connect_addr(bind: &str) -> String {
    match bind.rsplit_once(':') {
        Some(("0.0.0.0" | "[::]" | "::" | "", port)) => format!("127.0.0.1:{port}"),
        _ => bind.to_owned(),
    }
}

/// Lines of `log` from byte `offset` that report device memory running out.
///
/// # Errors
///
/// The I/O error of reading the log.
pub fn count_oom_lines(log: &Path, offset: u64) -> std::io::Result<u64> {
    let bytes = std::fs::read(log)?;
    let tail = bytes
        .get(usize::try_from(offset).unwrap_or(usize::MAX)..)
        .unwrap_or_default();
    let count = String::from_utf8_lossy(tail)
        .lines()
        .filter(|l| {
            let l = l.to_ascii_lowercase();
            l.contains("out of memory") || l.contains("out_of_memory")
        })
        .count();
    Ok(count as u64)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_wildcard_bind_is_reached_on_loopback_and_a_concrete_one_as_is() {
        assert_eq!(connect_addr("0.0.0.0:8710"), "127.0.0.1:8710");
        assert_eq!(connect_addr("[::]:8710"), "127.0.0.1:8710");
        assert_eq!(connect_addr("127.0.0.1:9"), "127.0.0.1:9");
        assert_eq!(connect_addr("10.1.2.3:80"), "10.1.2.3:80");
    }

    #[test]
    fn only_lines_after_the_offset_that_say_out_of_memory_are_counted() {
        let dir = tempfile::tempdir().unwrap();
        let log = dir.path().join("engine.log");
        let head = "startup: CUDA_ERROR_OUT_OF_MEMORY while loading\n";
        let tail = "ok\nERROR cuda: Out Of Memory (12 MiB)\nfine\ntorch OUT OF MEMORY again\n";
        std::fs::write(&log, format!("{head}{tail}")).unwrap();
        assert_eq!(count_oom_lines(&log, 0).unwrap(), 3);
        assert_eq!(count_oom_lines(&log, head.len() as u64).unwrap(), 2);
    }
}
