//! The re-decode engine end to end on a scripted decoder: a real ring, sink, worker thread and
//! `OldestFormer`, no model.

use crate::common::collect_until;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ot_engine_live::asr::decoder::{DecodeRequest, Decoded, FamilyDecoder, TimedWord};
use ot_engine_live::asr::redecode::{RedecodeEngine, SpeechFactory, SpeechSource, WindowTimes};
use ot_engine_live::asr::window::{RedecodeConfig, SpeechPoll};
use ot_engine_live::asr::{AsrSession, AsrSessionCfg, LanguageCover, LiveAsr};
use ot_engine_live::clock::SessionTime;
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::{Captions, DegradedWhat, LiveEngineKind, ServerEvent};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::{SlotLease, SlotTable};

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
                    alignatt: None,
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
    rig_on(Arc::new(Counting))
}

fn rig_on(decoder: Arc<dyn FamilyDecoder>) -> Rig {
    let voice = Voice::default();
    let factory_voice = voice.clone();
    let speech: SpeechFactory = Arc::new(move || Ok(Box::new(factory_voice.clone())));
    let engine = RedecodeEngine::start(
        decoder,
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
        lookahead: None,
        captions,
        whisper_model: None,
        parakeet_model: None,
        sink: sink.clone(),
        ring: Arc::clone(ring),
    }
}

/// Opens session `s1` on `engine` over a one-slot table; the lease must outlive the session.
fn open_session(
    engine: &RedecodeEngine,
    kind: LiveEngineKind,
    captions: Captions,
    ring: &Arc<PcmRing>,
    sink: &EventSink,
) -> (Box<dyn AsrSession>, SlotLease<LiveEngineKind>) {
    let slots = SlotTable::new([(kind, 1)], Duration::from_secs(30));
    let lease = slots.reserve(kind, "s1", Instant::now()).unwrap();
    let session = engine.open(&cfg(captions, ring, sink), &lease).unwrap();
    (session, lease)
}

/// A ring holding `samples` of silence, so the window has audio to cut.
fn ring_with(samples: usize) -> Arc<PcmRing> {
    let ring = Arc::new(PcmRing::new(16_000 * 60));
    ring.write(0, &vec![0; samples], Instant::now()).unwrap();
    ring
}

/// Makes the next poll report speech starting at the session's origin.
fn speech_starts(voice: &Voice) {
    *voice.0.lock().unwrap() = SpeechPoll {
        started_at: Some(SessionTime(0)),
        ended_at: None,
    };
}

/// Starts a [`RedecodeEngine`] on `decoder` with a speech source nobody drives.
fn start_idle(decoder: Arc<dyn FamilyDecoder>) -> RedecodeEngine {
    let speech: SpeechFactory = Arc::new(|| Ok(Box::new(Voice::default())));
    RedecodeEngine::start(
        decoder,
        RedecodeConfig::default(),
        LanguageCover::every(),
        speech,
    )
    .unwrap()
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
    let ring = ring_with(48_000);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::Live,
        &ring,
        &sink,
    );

    speech_starts(&voice);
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
    let ring = ring_with(24_000);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::Live,
        &ring,
        &sink,
    );
    speech_starts(&voice);
    session.on_audio(&ring, SessionTime(24_000));
    collect_until(&sink, |g| !g.is_empty());
    session.on_stop();
    let got = collect_until(&sink, |g| !g.is_empty());
    assert_eq!(
        got.iter().map(words).collect::<Vec<_>>(),
        ["final:w0 w1 w2:eou"]
    );
}

/// Answers as [`Counting`] does, `delay` later: the last window of a stop is still being decoded
/// when the session would end.
struct Slow(Duration);

impl FamilyDecoder for Slow {
    fn kind(&self) -> LiveEngineKind {
        Counting.kind()
    }
    fn model(&self) -> &str {
        "slow"
    }
    fn word_separator(&self) -> &'static str {
        " "
    }
    fn max_batch(&self) -> usize {
        1
    }
    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        std::thread::sleep(self.0);
        Counting.decode(batch)
    }
}

#[tokio::test]
async fn a_stopped_session_is_flushed_only_once_its_last_final_is_sent() {
    let Rig { engine, voice } = rig_on(Arc::new(Slow(Duration::from_millis(150))));
    let ring = ring_with(24_000);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::Live,
        &ring,
        &sink,
    );
    speech_starts(&voice);
    session.on_audio(&ring, SessionTime(24_000));
    session.on_stop();
    tokio::time::timeout(Duration::from_secs(5), session.stopped())
        .await
        .expect("the session flushes");
    let sent: Vec<String> = sink.drain().iter().map(|f| words(&f.event)).collect();
    assert_eq!(
        sent.last().map(String::as_str),
        Some("final:w0 w1 w2:eou"),
        "{sent:?}"
    );
}

#[tokio::test]
async fn a_session_that_shows_no_captions_is_flushed_at_once() {
    let Rig { engine, .. } = rig();
    let ring = ring_with(0);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::AfterSession,
        &ring,
        &sink,
    );
    session.on_stop();
    tokio::time::timeout(Duration::from_secs(1), session.stopped())
        .await
        .expect("nothing to flush");
}

#[test]
fn a_session_that_shows_no_captions_decodes_nothing() {
    let Rig { engine, voice } = rig();
    let ring = ring_with(48_000);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::AfterSession,
        &ring,
        &sink,
    );
    speech_starts(&voice);
    session.on_audio(&ring, SessionTime(48_000));
    session.on_stop();
    assert_eq!((engine.windows_decoded(), sink.drain().len()), (0, 0));
}

/// A decoder that records which sessions it was told have ended.
#[derive(Clone, Default)]
struct Watching {
    ended: Arc<Mutex<Vec<String>>>,
    /// Holds on the decoder's model alive now.
    held: Arc<AtomicUsize>,
}

/// One hold on [`Watching`]'s model, counted while it lives.
struct Held(Arc<AtomicUsize>);

impl Drop for Held {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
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
    fn hold(&self) -> Result<Option<ot_engine_asr::ModelHold>, LiveError> {
        self.held.fetch_add(1, Ordering::SeqCst);
        Ok(Some(Box::new(Held(Arc::clone(&self.held)))))
    }
}

#[test]
fn a_session_that_is_released_tells_the_decoder_once() {
    let watching = Watching::default();
    let engine = start_idle(Arc::new(watching.clone()));
    let ring = ring_with(0);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Whisper,
        Captions::Live,
        &ring,
        &sink,
    );
    session.on_stop();
    assert!(watching.ended.lock().unwrap().is_empty(), "still held");
    drop(session);
    assert_eq!(*watching.ended.lock().unwrap(), ["s1"]);
}

/// A live session keeps its model on the card from open to release, not only while a window is
/// in flight: between two windows a batch job's load must not evict it.
#[test]
fn a_session_holds_its_model_until_it_is_released() {
    let watching = Watching::default();
    let engine = start_idle(Arc::new(watching.clone()));
    let ring = ring_with(0);
    let sink = EventSink::new();
    let (mut session, lease) = open_session(
        &engine,
        LiveEngineKind::Whisper,
        Captions::Live,
        &ring,
        &sink,
    );
    assert_eq!(watching.held.load(Ordering::SeqCst), 1, "held from open");
    session.on_stop();
    assert_eq!(
        watching.held.load(Ordering::SeqCst),
        1,
        "held until released"
    );
    drop(session);
    assert_eq!(
        watching.held.load(Ordering::SeqCst),
        0,
        "given back on release"
    );
    // A session that shows no captions decodes nothing and holds nothing.
    let silent = engine
        .open(&cfg(Captions::AfterSession, &ring, &sink), &lease)
        .unwrap();
    assert_eq!(watching.held.load(Ordering::SeqCst), 0);
    drop(silent);
}

/// Fails the first `fail` windows it is given, then answers one word per half second.
struct Flaky(AtomicUsize, Vec<bool>);

impl FamilyDecoder for Flaky {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Parakeet
    }
    fn model(&self) -> &str {
        "flaky"
    }
    fn word_separator(&self) -> &'static str {
        " "
    }
    fn max_batch(&self) -> usize {
        1
    }
    fn decode(&self, batch: &[DecodeRequest<'_>]) -> Vec<Result<Decoded, LiveError>> {
        let call = self.0.fetch_add(1, Ordering::SeqCst);
        let ok = self.1.get(call).copied().unwrap_or(true);
        batch
            .iter()
            .map(|r| {
                if !ok {
                    return Err(LiveError::Failed("scripted".to_owned()));
                }
                Ok(Decoded {
                    words: vec![TimedWord {
                        start: 0.0,
                        end: 0.4,
                        text: format!("w{}", r.samples.len() / 16_000),
                        conf: 1.0,
                    }],
                    segment_ends: vec![0.4],
                    alignatt: None,
                })
            })
            .collect()
    }
}

fn is_degraded(e: &ServerEvent) -> bool {
    matches!(
        e,
        ServerEvent::Degraded {
            what: DegradedWhat::PartialsSkipped,
            ..
        }
    )
}

#[test]
fn a_run_of_skipped_windows_is_said_once_and_a_decoded_window_ends_the_run() {
    let voice = Voice::default();
    let factory_voice = voice.clone();
    let speech: SpeechFactory = Arc::new(move || Ok(Box::new(factory_voice.clone())));
    // Windows 1 and 2 fail, 3 decodes, 4 fails again.
    let decoder = Flaky(Default::default(), vec![false, false, true, false]);
    let engine = RedecodeEngine::start(
        Arc::new(decoder),
        RedecodeConfig::default(),
        LanguageCover::every(),
        speech,
    )
    .unwrap();
    let ring = ring_with(16_000 * 6);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::Live,
        &ring,
        &sink,
    );
    speech_starts(&voice);
    let mut seen = Vec::new();
    for second in 1..=4_u64 {
        let want = engine.windows_decoded() + 1;
        session.on_audio(&ring, SessionTime(second * 16_000));
        let give_up = Instant::now() + Duration::from_secs(5);
        while engine.windows_decoded() < want {
            assert!(Instant::now() < give_up, "window {second} never decoded");
            std::thread::sleep(Duration::from_millis(5));
        }
        // Let the answer's events reach the sink.
        std::thread::sleep(Duration::from_millis(50));
        seen.extend(sink.drain().into_iter().map(|f| f.event));
    }
    let degraded = seen.iter().filter(|e| is_degraded(e)).count();
    assert_eq!(degraded, 2, "one per run of skipped windows: {seen:?}");
    let order: Vec<bool> = seen.iter().map(is_degraded).collect();
    assert!(order.first() == Some(&true), "the first skip is said first");
}

#[test]
fn each_decoded_window_reports_how_long_it_waited_for_its_answer() {
    // A window is queued when its audio is due and answered after the decoder returns: the
    // engine reports that span (the live window lag a loaded GPU stretches), one per window.
    let seen: Arc<Mutex<Vec<Duration>>> = Arc::default();
    let record = Arc::clone(&seen);
    let Rig { engine, voice } = rig_on(Arc::new(Slow(Duration::from_millis(60))));
    let engine = engine.with_window_latency(Arc::new(move |d| record.lock().unwrap().push(d)));
    let ring = ring_with(32_000);
    let sink = EventSink::new();
    let (mut session, _lease) = open_session(
        &engine,
        LiveEngineKind::Parakeet,
        Captions::Live,
        &ring,
        &sink,
    );
    speech_starts(&voice);
    session.on_audio(&ring, SessionTime(16_000));
    collect_until(&sink, |g| !g.is_empty());
    session.on_audio(&ring, SessionTime(32_000));
    collect_until(&sink, |g| g.len() >= 2);
    let seen = seen.lock().unwrap().clone();
    assert_eq!(seen.len(), 2, "{seen:?}");
    assert!(
        seen.iter().all(|d| *d >= Duration::from_millis(60)),
        "each covers its decode: {seen:?}"
    );
    session.on_stop();
}

#[test]
fn a_window_queued_behind_a_slow_batch_reports_its_wait_apart_from_its_decode() {
    // One decoder slot and a 60 ms decode: the second session's window waits for the first
    // session's batch, then decodes in its own. Its queue time holds the wait, its compute time
    // only its own decode.
    let seen: Arc<Mutex<Vec<WindowTimes>>> = Arc::default();
    let record = Arc::clone(&seen);
    let Rig { engine, voice } = rig_on(Arc::new(Slow(Duration::from_millis(60))));
    let engine = engine.with_window_times(Arc::new(move |t| record.lock().unwrap().push(t)));
    let slots = SlotTable::new([(LiveEngineKind::Parakeet, 2)], Duration::from_secs(30));
    let mut sessions = Vec::new();
    for id in ["s1", "s2"] {
        let ring = Arc::new(PcmRing::new(16_000 * 60));
        ring.write(0, &vec![0; 16_000], Instant::now()).unwrap();
        let sink = EventSink::new();
        let lease = slots
            .reserve(LiveEngineKind::Parakeet, id, Instant::now())
            .unwrap();
        let mut cfg = cfg(Captions::Live, &ring, &sink);
        cfg.session_uuid = id.into();
        let session = engine.open(&cfg, &lease).unwrap();
        sessions.push((session, ring, sink, lease));
    }
    for (session, ring, _, _) in &mut sessions {
        *voice.0.lock().unwrap() = SpeechPoll {
            started_at: Some(SessionTime(0)),
            ended_at: None,
        };
        session.on_audio(ring, SessionTime(16_000));
    }
    for (_, _, sink, _) in &sessions {
        collect_until(sink, |g| !g.is_empty());
    }
    let seen = seen.lock().unwrap().clone();
    assert_eq!(seen.len(), 2, "{seen:?}");
    assert!(
        seen.iter()
            .all(|t| t.compute >= Duration::from_millis(60)
                && t.compute < Duration::from_millis(500)),
        "compute is one decode: {seen:?}"
    );
    let waited = seen.iter().map(|t| t.queue).max().unwrap();
    assert!(
        waited >= Duration::from_millis(50),
        "the second window waited for the first batch: {seen:?}"
    );
    for (mut session, ..) in sessions {
        session.on_stop();
    }
}

/// A decoder whose sessions run on the model they name, and which records the sessions it opened.
#[derive(Default)]
struct Named(Mutex<Vec<(String, Option<String>)>>);

impl FamilyDecoder for Named {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::Whisper
    }
    fn model(&self) -> &str {
        "slot"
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
    fn open_session(
        &self,
        session_uuid: &str,
        model: Option<&str>,
    ) -> Result<Option<ot_engine_asr::ModelHold>, LiveError> {
        self.0
            .lock()
            .unwrap()
            .push((session_uuid.to_owned(), model.map(str::to_owned)));
        Ok(None)
    }
    fn session_model(&self, model: Option<&str>) -> String {
        model.unwrap_or("slot").to_owned()
    }
}

/// A session opens on the model its token names (`AsrSessionCfg::whisper_model`), and `ready`
/// reports that model, the one that decodes it, not the engine's own.
#[test]
fn a_session_opens_on_and_reports_the_model_it_names() {
    let decoder = Arc::new(Named::default());
    let r = rig_on(Arc::clone(&decoder) as Arc<dyn FamilyDecoder>);
    let (ring, sink) = (ring_with(16_000), EventSink::new());
    let cfg = AsrSessionCfg {
        whisper_model: Some("whisper-small".into()),
        ..cfg(Captions::Live, &ring, &sink)
    };
    assert_eq!(r.engine.session_info(&cfg).model, "whisper-small");
    assert_eq!(r.engine.info().model, "slot");
    let slots = SlotTable::new([(LiveEngineKind::Whisper, 1)], Duration::from_secs(30));
    let lease = slots
        .reserve(LiveEngineKind::Whisper, "s1", Instant::now())
        .unwrap();
    drop(r.engine.open(&cfg, &lease).unwrap());
    assert_eq!(
        *decoder.0.lock().unwrap(),
        [("s1".to_owned(), Some("whisper-small".to_owned()))]
    );
}
