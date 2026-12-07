//! The re-decode engine end to end on a scripted decoder: a real ring, sink, worker thread and
//! `OldestFormer`, no model.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ot_engine_live::asr::decoder::{DecodeRequest, Decoded, FamilyDecoder, TimedWord};
use ot_engine_live::asr::redecode::{RedecodeEngine, SpeechFactory, SpeechSource};
use ot_engine_live::asr::window::{RedecodeConfig, SpeechPoll};
use ot_engine_live::asr::{AsrSessionCfg, LanguageCover, LiveAsr};
use ot_engine_live::clock::SessionTime;
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::{Captions, LiveEngineKind, ServerEvent};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::SlotTable;

/// One word per half second of the window: the answer grows with the audio, so consecutive
/// answers agree on everything but the newest words.
struct Counting;

impl FamilyDecoder for Counting {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn model(&self) -> &str {
        "counting"
    }
    fn word_separator(&self) -> &'static str {
        " "
    }
    fn max_batch(&self) -> usize {
        4
    }
    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        batch
            .iter()
            .map(|r| {
                let n = r.samples.len() / 8_000;
                Ok(Decoded {
                    words: (0..n)
                        .map(|i| TimedWord {
                            start: i as f64 * 0.5,
                            end: i as f64 * 0.5 + 0.4,
                            text: format!("w{i}"),
                            conf: 1.0,
                        })
                        .collect(),
                    segment_ends: vec![n as f64 * 0.5],
                })
            })
            .collect()
    }
}

#[derive(Clone, Default)]
struct Voice(Arc<Mutex<SpeechPoll>>);

impl SpeechSource for Voice {
    fn poll(&mut self, _ring: &PcmRing, _now: SessionTime) -> SpeechPoll {
        std::mem::take(&mut *self.0.lock().unwrap())
    }
}

struct Rig {
    engine: RedecodeEngine,
    voice: Voice,
}

fn rig() -> Rig {
    let voice = Voice::default();
    let factory_voice = voice.clone();
    let speech: SpeechFactory = Arc::new(move || Ok(Box::new(factory_voice.clone())));
    let engine = RedecodeEngine::start(
        Arc::new(Counting),
        RedecodeConfig::default(),
        LanguageCover::every(),
        speech,
    )
    .unwrap();
    Rig { engine, voice }
}

fn cfg(captions: Captions, ring: &Arc<PcmRing>, sink: &EventSink) -> AsrSessionCfg {
    AsrSessionCfg {
        session_uuid: "s1".into(),
        language: "en".into(),
        lookahead_ms: 160,
        captions,
        sink: sink.clone(),
        ring: Arc::clone(ring),
    }
}

/// Drains `sink` until `done` accepts what has arrived; fails after five seconds.
fn collect_until(sink: &EventSink, done: impl Fn(&[ServerEvent]) -> bool) -> Vec<ServerEvent> {
    let mut got = Vec::new();
    let give_up = Instant::now() + Duration::from_secs(5);
    while !done(&got) {
        assert!(Instant::now() < give_up, "timed out; got {got:?}");
        got.extend(sink.drain().into_iter().map(|f| f.event));
        std::thread::sleep(Duration::from_millis(5));
    }
    got
}

fn words(e: &ServerEvent) -> String {
    match e {
        ServerEvent::Partial { text, .. } => format!("partial:{text}"),
        ServerEvent::Final { words, eou, .. } => format!(
            "final:{}{}",
            words
                .iter()
                .map(|w| w.w.as_str())
                .collect::<Vec<_>>()
                .join(" "),
            if *eou { ":eou" } else { "" }
        ),
        other => format!("{other:?}"),
    }
}

#[test]
fn a_session_commits_what_two_answers_agree_on_and_flushes_at_the_speech_end() {
    let Rig { engine, voice } = rig();
    let ring = Arc::new(PcmRing::new(16_000 * 60));
    ring.write(0, &vec![0; 48_000], Instant::now()).unwrap();
    let sink = EventSink::new();
    let slots = SlotTable::new([(LiveEngineKind::Parakeet, 1)], Duration::from_secs(30));
    let lease = slots
        .reserve(LiveEngineKind::Parakeet, "s1", Instant::now())
        .unwrap();
    let mut session = engine
        .open(&cfg(Captions::Live, &ring, &sink), &lease)
        .unwrap();

    *voice.0.lock().unwrap() = SpeechPoll {
        started_at: Some(SessionTime(0)),
        ended_at: None,
    };
    session.on_audio(&ring, SessionTime(16_000));
    let got = collect_until(&sink, |g| !g.is_empty());
    assert_eq!(got.iter().map(words).collect::<Vec<_>>(), ["partial:w0 w1"]);

    session.on_audio(&ring, SessionTime(32_000));
    let got = collect_until(&sink, |g| g.len() >= 2);
    assert_eq!(
        got.iter().map(words).collect::<Vec<_>>(),
        ["final:w0 w1", "partial:w2 w3"]
    );

    *voice.0.lock().unwrap() = SpeechPoll {
        started_at: None,
        ended_at: Some(SessionTime(48_000)),
    };
    session.on_audio(&ring, SessionTime(48_000));
    let got = collect_until(&sink, |g| !g.is_empty());
    assert_eq!(
        got.iter().map(words).collect::<Vec<_>>(),
        ["final:w2 w3 w4 w5:eou"]
    );
    session.on_stop();
    assert_eq!(engine.windows_decoded(), 3);
}

#[test]
fn a_session_stop_flushes_the_open_utterance() {
    let Rig { engine, voice } = rig();
    let ring = Arc::new(PcmRing::new(16_000 * 60));
    ring.write(0, &vec![0; 24_000], Instant::now()).unwrap();
    let sink = EventSink::new();
    let slots = SlotTable::new([(LiveEngineKind::Parakeet, 1)], Duration::from_secs(30));
    let lease = slots
        .reserve(LiveEngineKind::Parakeet, "s1", Instant::now())
        .unwrap();
    let mut session = engine
        .open(&cfg(Captions::Live, &ring, &sink), &lease)
        .unwrap();
    *voice.0.lock().unwrap() = SpeechPoll {
        started_at: Some(SessionTime(0)),
        ended_at: None,
    };
    session.on_audio(&ring, SessionTime(24_000));
    collect_until(&sink, |g| !g.is_empty());
    session.on_stop();
    let got = collect_until(&sink, |g| !g.is_empty());
    assert_eq!(
        got.iter().map(words).collect::<Vec<_>>(),
        ["final:w0 w1 w2:eou"]
    );
}

#[test]
fn a_session_that_shows_no_captions_decodes_nothing() {
    let Rig { engine, voice } = rig();
    let ring = Arc::new(PcmRing::new(16_000 * 60));
    ring.write(0, &vec![0; 48_000], Instant::now()).unwrap();
    let sink = EventSink::new();
    let slots = SlotTable::new([(LiveEngineKind::Parakeet, 1)], Duration::from_secs(30));
    let lease = slots
        .reserve(LiveEngineKind::Parakeet, "s1", Instant::now())
        .unwrap();
    let mut session = engine
        .open(&cfg(Captions::AfterSession, &ring, &sink), &lease)
        .unwrap();
    *voice.0.lock().unwrap() = SpeechPoll {
        started_at: Some(SessionTime(0)),
        ended_at: None,
    };
    session.on_audio(&ring, SessionTime(48_000));
    session.on_stop();
    assert_eq!((engine.windows_decoded(), sink.drain().len()), (0, 0));
}

/// A decoder that records which sessions it was told have ended.
#[derive(Clone, Default)]
struct Watching {
    ended: Arc<Mutex<Vec<String>>>,
}

impl FamilyDecoder for Watching {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Whisper
    }
    fn model(&self) -> &str {
        "watching"
    }
    fn word_separator(&self) -> &'static str {
        ""
    }
    fn max_batch(&self) -> usize {
        1
    }
    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        batch.iter().map(|_| Ok(Decoded::default())).collect()
    }
    fn end_session(&self, session_uuid: &str) {
        self.ended.lock().unwrap().push(session_uuid.to_owned());
    }
}

#[test]
fn a_session_that_is_released_tells_the_decoder_once() {
    let watching = Watching::default();
    let speech: SpeechFactory = Arc::new(|| Ok(Box::new(Voice::default())));
    let engine = RedecodeEngine::start(
        Arc::new(watching.clone()),
        RedecodeConfig::default(),
        LanguageCover::every(),
        speech,
    )
    .unwrap();
    let ring = Arc::new(PcmRing::new(16_000 * 60));
    let sink = EventSink::new();
    let slots = SlotTable::new([(LiveEngineKind::Whisper, 1)], Duration::from_secs(30));
    let lease = slots
        .reserve(LiveEngineKind::Whisper, "s1", Instant::now())
        .unwrap();
    let mut session = engine
        .open(&cfg(Captions::Live, &ring, &sink), &lease)
        .unwrap();
    session.on_stop();
    assert!(watching.ended.lock().unwrap().is_empty(), "still held");
    drop(session);
    assert_eq!(*watching.ended.lock().unwrap(), ["s1"]);
}
