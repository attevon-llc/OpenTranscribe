//! The server-side latency of what a session shows: for each event the sink queues, the time
//! since the audio it is about arrived (the ring's arrival stamp of the frame holding that
//! sample). Network transit to the client is not in it; `scripts/bench/score_live_latency.py` measures
//! the end-to-end view from the client's log.
//!
//! A word is identified by its position in its utterance, as the protocol defines it: a `final`'s
//! words sit at its `idx`, a `partial`'s words start at the count of words already final in that
//! utterance. So a word the engine re-times or re-punctuates while it is still a partial is
//! measured once, at the first event that showed its position, and once more when a `final`
//! commits it.
//!
//! Rows (`ot_engine_live_*`): `word_latency_seconds{engine,kind="partial"}` (first event showing
//! the position, a `final` included), `{kind="final"}` (the `final` committing it), and
//! `eou_latency_seconds{engine}` (an utterance's last `final`), each against the arrival of the
//! frame holding the word's end; `speaker_label_seconds` and `identity_seconds` (a speaker's first
//! identity or suggestion) against the arrival of the frame holding its `first_heard`. Audio the
//! ring no longer holds (`live.ring_s` behind) has no stamp and is not observed.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::time::Instant;

use ot_engine_core::live_metrics::LiveMetrics;
use ot_engine_core::metrics::{EngineLabels, Histogram, LiveEngine, WordKind, WordLabels};

use crate::protocol::{ServerEvent, Word};
use crate::ring::PcmRing;

/// The histograms of one session's ASR engine.
#[derive(Debug)]
struct WordRows {
    first: Histogram,
    committed: Histogram,
    eou: Histogram,
}

/// Measures the events of one session as its sink queues them.
#[derive(Debug)]
pub(crate) struct LatencyProbe {
    ring: Arc<PcmRing>,
    words: Option<WordRows>,
    label: Histogram,
    identity: Histogram,
    /// Per utterance: words final, and positions shown so far (always a prefix of the utterance).
    final_to: HashMap<u64, u64>,
    shown_to: HashMap<u64, u64>,
    heard: HashMap<u32, f64>,
    identified: HashSet<u32>,
}

impl LatencyProbe {
    /// A probe over `ring` into `metrics`; `engine` is the session's ASR engine (`None`: no words).
    #[must_use]
    pub(crate) fn new(
        ring: Arc<PcmRing>,
        metrics: &LiveMetrics,
        engine: Option<LiveEngine>,
    ) -> Self {
        let words = engine.map(|engine| {
            let row = |kind| {
                metrics
                    .word_latency_seconds
                    .get_or_create(&WordLabels { engine, kind })
                    .clone()
            };
            WordRows {
                first: row(WordKind::Partial),
                committed: row(WordKind::Final),
                eou: metrics
                    .eou_latency_seconds
                    .get_or_create(&EngineLabels { engine })
                    .clone(),
            }
        });
        Self {
            ring,
            words,
            label: metrics.speaker_label_seconds.clone(),
            identity: metrics.identity_seconds.clone(),
            final_to: HashMap::new(),
            shown_to: HashMap::new(),
            heard: HashMap::new(),
            identified: HashSet::new(),
        }
    }

    /// Observes `event`, queued at `now`.
    pub(crate) fn observe(&mut self, event: &ServerEvent, now: Instant) {
        match event {
            ServerEvent::Partial { utt, words, .. } => {
                let base = self.final_to.get(utt).copied().unwrap_or(0);
                self.shown(*utt, base, words, now);
            }
            ServerEvent::Final {
                utt,
                idx,
                words,
                eou,
                ..
            } => {
                self.committed(*utt, *idx, words, now);
                if *eou {
                    self.ended(*utt, words, now);
                }
            }
            ServerEvent::Speaker {
                speaker,
                first_heard,
            } => {
                self.heard.entry(*speaker).or_insert(*first_heard);
                self.since(*first_heard, now, &self.label);
            }
            ServerEvent::SpeakerIdentity { speaker, .. }
            | ServerEvent::SpeakerSuggestion { speaker, .. } => {
                if let Some(&heard) = self.heard.get(speaker)
                    && self.identified.insert(*speaker)
                {
                    self.since(heard, now, &self.identity);
                }
            }
            _ => {}
        }
    }

    /// Positions `base..` show `words`: each one shown for the first time is observed.
    fn shown(&mut self, utt: u64, base: u64, words: &[Word], now: Instant) {
        let shown = self.shown_to.entry(utt).or_insert(0);
        let from = *shown;
        *shown = from.max(base + words.len() as u64);
        if let Some(rows) = &self.words {
            for (pos, word) in (base..).zip(words) {
                if pos >= from {
                    self.since(word.end, now, &rows.first);
                }
            }
        }
    }

    fn committed(&mut self, utt: u64, idx: u64, words: &[Word], now: Instant) {
        self.shown(utt, idx, words, now);
        let committed = self.final_to.entry(utt).or_insert(0);
        let from = *committed;
        *committed = from.max(idx + words.len() as u64);
        if let Some(rows) = &self.words {
            for (pos, word) in (idx..).zip(words) {
                if pos >= from {
                    self.since(word.end, now, &rows.committed);
                }
            }
        }
    }

    /// The utterance's last `final`: its last word against the end-of-utterance row.
    fn ended(&mut self, utt: u64, words: &[Word], now: Instant) {
        if let (Some(rows), Some(last)) = (&self.words, words.last()) {
            self.since(last.end, now, &rows.eou);
        }
        self.final_to.remove(&utt);
        self.shown_to.remove(&utt);
    }

    /// Observes `now` minus the arrival of the frame holding the sample at session second `at`.
    fn since(&self, at: f64, now: Instant, into: &Histogram) {
        let Some(sample) = crate::clock::SessionTime::from_seconds(at).0.checked_sub(1) else {
            return;
        };
        if let Some(arrived) = self.ring.arrival_of(sample) {
            into.observe(now.saturating_duration_since(arrived).as_secs_f64());
        }
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use ot_engine_core::metrics::EngineMetrics;

    use super::*;

    fn word(w: &str, end: f64) -> Word {
        Word {
            w: w.into(),
            start: end - 0.1,
            end,
            conf: 1.0,
            speaker: None,
        }
    }

    /// A ring of 3 s whose frame of second `n` (0, 1, 2) arrived at `t0 + n s`, and a probe on it.
    fn probe(metrics: &EngineMetrics) -> (LatencyProbe, Instant) {
        let ring = Arc::new(PcmRing::new(16_000 * 10));
        let t0 = Instant::now();
        for n in 0..3_u64 {
            ring.write(n * 16_000, &[0; 16_000], t0 + Duration::from_secs(n))
                .unwrap();
        }
        let p = LatencyProbe::new(ring, &metrics.live, Some(LiveEngine::Parakeet));
        (p, t0)
    }

    /// `(count, sum)` of one rendered series.
    fn row(metrics: &EngineMetrics, name: &str, labels: &str) -> (u64, f64) {
        let text = metrics.render().unwrap();
        let value = |suffix: &str| {
            text.lines()
                .find_map(|l| l.strip_prefix(&format!("{name}_{suffix}{labels} ")))
                .unwrap()
                .parse::<f64>()
                .unwrap()
        };
        (value("count") as u64, value("sum"))
    }

    const PARTIAL: &str = r#"{engine="parakeet",kind="partial"}"#;
    const FINAL: &str = r#"{engine="parakeet",kind="final"}"#;
    const WORDS: &str = "ot_engine_live_word_latency_seconds";

    #[test]
    fn a_retimed_partial_word_is_measured_once_and_again_when_committed() {
        let metrics = EngineMetrics::default();
        let (mut p, t0) = probe(&metrics);
        let partial = |words| ServerEvent::Partial {
            utt: 1,
            rev: 0,
            text: String::new(),
            words,
        };
        // "Hello" ends in the frame that arrived at t0 + 1 s; shown 300 ms later.
        p.observe(
            &partial(vec![word("Hello", 1.5)]),
            t0 + Duration::from_millis(1_300),
        );
        // Re-timed and re-punctuated, plus a new word: only the new word is a first display.
        p.observe(
            &partial(vec![word("Hello,", 1.9), word("there", 2.5)]),
            t0 + Duration::from_millis(2_600),
        );
        assert_eq!(row(&metrics, WORDS, PARTIAL), (2, 0.3 + 0.6));
        let final_ = ServerEvent::Final {
            utt: 1,
            idx: 0,
            words: vec![word("Hello,", 1.9)],
            speaker: None,
            eou: false,
        };
        p.observe(&final_, t0 + Duration::from_millis(2_000));
        assert_eq!(row(&metrics, WORDS, FINAL), (1, 1.0));
        assert_eq!(
            row(&metrics, WORDS, PARTIAL).0,
            2,
            "a committed word shown before"
        );
        // The next partial starts after the committed word: "there" again is not new.
        p.observe(
            &partial(vec![word("there", 2.5)]),
            t0 + Duration::from_millis(2_700),
        );
        assert_eq!(row(&metrics, WORDS, PARTIAL).0, 2);
    }

    #[test]
    fn an_utterance_end_a_speaker_and_its_first_identity_are_measured() {
        let metrics = EngineMetrics::default();
        let (mut p, t0) = probe(&metrics);
        let final_ = ServerEvent::Final {
            utt: 1,
            idx: 0,
            words: vec![word("a", 0.5), word("b", 2.2)],
            speaker: None,
            eou: true,
        };
        p.observe(&final_, t0 + Duration::from_millis(2_400));
        let eou = r#"{engine="parakeet"}"#;
        let got = row(&metrics, "ot_engine_live_eou_latency_seconds", eou);
        assert_eq!(got.0, 1);
        assert!((got.1 - 0.4).abs() < 1e-9, "{got:?}");
        p.observe(
            &ServerEvent::Speaker {
                speaker: 3,
                first_heard: 1.2,
            },
            t0 + Duration::from_millis(1_800),
        );
        let got = row(&metrics, "ot_engine_live_speaker_label_seconds", "");
        assert_eq!(got.0, 1);
        assert!((got.1 - 0.8).abs() < 1e-9, "{got:?}");
        let identity = || ServerEvent::SpeakerIdentity {
            speaker: 3,
            profile_uuid: "p".into(),
            confidence: 0.9,
            unconfirmed: true,
        };
        p.observe(&identity(), t0 + Duration::from_millis(2_500));
        p.observe(&identity(), t0 + Duration::from_millis(2_900));
        let got = row(&metrics, "ot_engine_live_identity_seconds", "");
        assert_eq!(got.0, 1, "only the first identity of a speaker");
        assert!((got.1 - 1.5).abs() < 1e-9, "{got:?}");
    }

    #[test]
    fn a_sink_measures_what_it_queues_once_given_a_probe() {
        let metrics = EngineMetrics::default();
        let (p, t0) = probe(&metrics);
        let sink = crate::sink::EventSink::new();
        let partial = || ServerEvent::Partial {
            utt: 1,
            rev: 0,
            text: String::new(),
            words: vec![word("a", 0.5)],
        };
        let at = crate::clock::SessionTime(8_000);
        sink.emit_at(partial(), at, t0 + Duration::from_millis(100));
        assert_eq!(row(&metrics, WORDS, PARTIAL).0, 0, "no probe yet");
        sink.measure(p);
        sink.emit_at(partial(), at, t0 + Duration::from_millis(200));
        assert_eq!(row(&metrics, WORDS, PARTIAL), (1, 0.2));
    }

    #[test]
    fn audio_the_ring_no_longer_holds_is_not_measured() {
        let metrics = EngineMetrics::default();
        let (mut p, t0) = probe(&metrics);
        let partial = ServerEvent::Partial {
            utt: 1,
            rev: 0,
            text: String::new(),
            words: vec![word("later", 9.0)],
        };
        p.observe(&partial, t0 + Duration::from_secs(10));
        assert_eq!(row(&metrics, WORDS, PARTIAL).0, 0);
    }
}
