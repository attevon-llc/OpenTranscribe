//! The run log, `ot-live-run/v1`: JSON lines the scorer reads.
//!
//! ```text
//! {"schema":"ot-live-run/v1","k":"run","started_unix_us":…,"plan":{…}}
//! {"k":"f","s":3,"n":120,"fs":1920000,"due":4800000,"us":4800123}
//!                                                       one audio frame: session, frame, first sample,
//!                                                       when it was due (its audio complete), sent µs
//! {"k":"e","s":3,"us":4800400,"ev":{…}}                 one server event as sent, with its receive µs
//! {"k":"metrics","phase":"start","text":"…"}            the engine's /metrics at start and end
//! {"k":"end","us":…,"lateness":{"frames":…,"p50_ms":…,"p99_ms":…,"max_ms":…}}
//! ```
//!
//! `us - due` of a frame is how late the harness sent it. A late frame hides delay from every
//! latency measured from its send (coordinated omission, Gil Tene's "How NOT to measure latency"),
//! so the scorer measures from `due` and the end line says how late the sends were: a run whose
//! lateness p99 is more than a few milliseconds measured the harness, not the engine.
//!
//! Every time is microseconds since the run's start (`started_unix_us`), taken from one monotonic
//! clock, so the scorer's differences never include a wall-clock step.

use std::io::Write;

use serde::Serialize;
use serde_json::Value;

/// `schema` of the first line.
pub(crate) const SCHEMA: &str = "ot-live-run/v1";

/// One line of the log.
#[derive(Debug, Clone, Serialize)]
#[serde(tag = "k")]
pub enum Line {
    /// First line.
    #[serde(rename = "run")]
    Run {
        /// `SCHEMA`.
        schema: &'static str,
        /// Wall-clock time of the run's zero, microseconds since the Unix epoch.
        started_unix_us: u64,
        /// The plan (or whatever describes the run).
        plan: Value,
    },
    /// An audio frame left.
    #[serde(rename = "f")]
    Frame {
        /// Session index.
        s: usize,
        /// Frame number.
        n: u64,
        /// First sample index in the frame.
        fs: u64,
        /// When it was due: its last sample captured, µs since the run's start.
        due: u64,
        /// Send time, µs since the run's start.
        us: u64,
    },
    /// A server event arrived.
    #[serde(rename = "e")]
    Event {
        /// Session index.
        s: usize,
        /// Receive time, µs since the run's start.
        us: u64,
        /// The event as the server sent it.
        ev: Value,
    },
    /// A scrape of the engine's `/metrics`.
    #[serde(rename = "metrics")]
    Metrics {
        /// `start` or `end`.
        phase: &'static str,
        /// The exposition text.
        text: String,
    },
    /// Last line.
    #[serde(rename = "end")]
    End {
        /// µs since the run's start.
        us: u64,
        /// How late the frames were sent; absent when none was.
        #[serde(skip_serializing_if = "Option::is_none")]
        lateness: Option<Lateness>,
    },
}

/// How late the frames of a run left, `us - due`, in milliseconds.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Lateness {
    /// Frames sent.
    pub frames: u64,
    /// Median.
    pub p50_ms: f64,
    /// 99th percentile.
    pub p99_ms: f64,
    /// Largest.
    pub max_ms: f64,
}

/// Writes lines to any sink, one JSON object per line, flushed on drop.
#[derive(Debug)]
pub(crate) struct Recorder<W: Write> {
    out: W,
}

impl<W: Write> Recorder<W> {
    /// A recorder over `out`.
    pub(crate) const fn new(out: W) -> Self {
        Self { out }
    }

    /// Appends one line.
    ///
    /// # Errors
    ///
    /// The sink's I/O error.
    pub(crate) fn write(&mut self, line: &Line) -> std::io::Result<()> {
        serde_json::to_writer(&mut self.out, line).map_err(std::io::Error::other)?;
        self.out.write_all(b"\n")
    }

    /// Flushes the sink.
    ///
    /// # Errors
    ///
    /// The sink's I/O error.
    pub(crate) fn flush(&mut self) -> std::io::Result<()> {
        self.out.flush()
    }

    /// Flushes and returns the sink.
    ///
    /// # Errors
    ///
    /// The sink's I/O error.
    #[cfg(test)]
    pub(crate) fn finish(mut self) -> std::io::Result<W> {
        self.out.flush()?;
        Ok(self.out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_line_is_one_json_object_with_its_kind() {
        let mut rec = Recorder::new(Vec::new());
        rec.write(&Line::Frame {
            s: 3,
            n: 120,
            fs: 1_920_000,
            due: 4_800_000,
            us: 4_800_123,
        })
        .unwrap_or_default();
        rec.write(&Line::Event {
            s: 3,
            us: 5,
            ev: serde_json::json!({"type":"ready"}),
        })
        .unwrap_or_default();
        let out = String::from_utf8(rec.finish().unwrap_or_default()).unwrap_or_default();
        assert_eq!(
            out,
            "{\"k\":\"f\",\"s\":3,\"n\":120,\"fs\":1920000,\"due\":4800000,\"us\":4800123}\n\
             {\"k\":\"e\",\"s\":3,\"us\":5,\"ev\":{\"type\":\"ready\"}}\n"
        );
    }
}
