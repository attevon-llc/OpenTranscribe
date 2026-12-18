//! Event lag of the simulated live streams, from the run log's own lines.
//!
//! The lag of an event is its receive time minus the send time of the frame that held the audio at
//! its `t`. What `t` is depends on the event: a `partial`'s `t` is the seconds of audio the server
//! had received when it computed the partial, so its lag is transit after the audio arrived
//! (`live.client.partial_transit_ms`, network included), not how late its words are; a `final`'s
//! `t` is the end of its last word, so its lag is that word's final latency
//! (`live.client.final_lag_ms`). Word latencies are scored per word by
//! `scripts/bench/score_live_latency.py` from the same log and measured server-side by the engine's
//! `ot_engine_live_word_latency_seconds`, which the capacity search judges.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use super::hist::{HistSummary, LatencyHist};
use crate::protocol::SAMPLE_RATE;
use crate::report::Line;
use crate::sim::LineSink;

/// What the lag sink collected.
#[derive(Debug, Default)]
pub(crate) struct Lag {
    frames: BTreeMap<usize, Vec<(u64, u64)>>,
    by_type: BTreeMap<String, LatencyHist>,
    events: u64,
    errors: u64,
}

/// What a report keeps of [`Lag`].
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct LagSummary {
    /// Events received over every session.
    pub events: u64,
    /// `error` events and harness-level connection problems.
    pub errors: u64,
    /// Lag histogram by event type.
    pub by_type: BTreeMap<String, HistSummary>,
}

impl Lag {
    fn observe(&mut self, line: &Line) {
        match line {
            Line::Frame { s, fs, us, .. } => self.frames.entry(*s).or_default().push((*fs, *us)),
            Line::Event { s, us, ev } => self.event(*s, *us, ev),
            _ => {}
        }
    }

    fn event(&mut self, session: usize, us: u64, ev: &serde_json::Value) {
        self.events += 1;
        let kind = ev
            .get("type")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("");
        if kind == "error" || kind == "harness_closed" || kind == "harness_unparsed" {
            self.errors += 1;
        }
        let Some(t) = ev.get("t").and_then(serde_json::Value::as_f64) else {
            return;
        };
        let sample = (t * f64::from(SAMPLE_RATE)) as u64;
        let Some(frames) = self.frames.get(&session) else {
            return;
        };
        // The frame that holds the last sample the server had received.
        let held = frames.partition_point(|(first, _)| *first < sample);
        let Some(&(_, sent_us)) = held.checked_sub(1).and_then(|i| frames.get(i)) else {
            return;
        };
        self.by_type
            .entry(kind.to_owned())
            .or_default()
            .record(Duration::from_micros(us.saturating_sub(sent_us)));
    }

    /// The summary so far.
    #[must_use]
    pub(crate) fn summary(&self) -> LagSummary {
        LagSummary {
            events: self.events,
            errors: self.errors,
            by_type: self
                .by_type
                .iter()
                .filter_map(|(k, h)| h.summary().map(|s| (k.clone(), s)))
                .collect(),
        }
    }
}

/// A [`LineSink`] feeding a [`Lag`] that the caller keeps a handle to.
#[derive(Debug, Clone, Default)]
pub(crate) struct LagSink {
    lag: Arc<Mutex<Lag>>,
}

impl LagSink {
    /// An empty sink.
    #[must_use]
    pub(crate) fn new() -> Self {
        Self::default()
    }

    /// The collected lag.
    pub(crate) fn lag(&self) -> MutexGuard<'_, Lag> {
        self.lag.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl LineSink for LagSink {
    fn accept(&mut self, line: &Line) -> std::io::Result<()> {
        self.lag().observe(line);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn frame(s: usize, n: u64, us: u64) -> Line {
        Line::Frame {
            s,
            n,
            fs: n * 640,
            due: us,
            us,
        }
    }

    fn event(s: usize, us: u64, t: f64) -> Line {
        Line::Event {
            s,
            us,
            ev: json!({"type": "partial", "t": t}),
        }
    }

    #[test]
    fn an_event_is_measured_from_the_frame_that_held_its_audio() {
        let mut sink = LagSink::new();
        // 40 ms frames: frame n covers samples [640n, 640n + 640) and is sent at 40_000 * n us.
        for n in 0..10 {
            sink.accept(&frame(0, n, 40_000 * n)).unwrap();
        }
        // t = 0.2 s = sample 3200 = the first sample of frame 5, whose predecessor (frame 4)
        // held the last sample received; sent at 160 ms, seen at 410 ms: lag 250 ms.
        sink.accept(&event(0, 410_000, 0.2)).unwrap();
        let s = sink.lag().summary();
        let h = &s.by_type["partial"];
        assert_eq!(h.count, 1);
        assert!((h.p50_ms - 250.0).abs() < 0.5, "{}", h.p50_ms);
    }

    #[test]
    fn sessions_do_not_borrow_each_others_frames_and_errors_are_counted() {
        let mut sink = LagSink::new();
        sink.accept(&frame(1, 0, 0)).unwrap();
        sink.accept(&event(0, 5, 0.1)).unwrap();
        sink.accept(&Line::Event {
            s: 1,
            us: 9,
            ev: json!({"type": "error"}),
        })
        .unwrap();
        let s = sink.lag().summary();
        assert!(s.by_type.is_empty());
        assert_eq!((s.events, s.errors), (2, 1));
    }
}
