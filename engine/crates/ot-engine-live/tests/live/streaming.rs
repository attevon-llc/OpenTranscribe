//! The streaming engine end to end on a fake model: a real ring, sink and tick thread. The fake
//! emits one word per chunk of audio it encodes, as scriptrs' `process` does it: every chunk a
//! stream has audio for, one chunk per stream per batch.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ot_engine_asr::parakeet::words::Token;
use ot_engine_live::asr::locales::Locales;
use ot_engine_live::asr::redecode::{SpeechFactory, SpeechSource};
use ot_engine_live::asr::streaming::{
    Lookaheads, StreamingBackend, StreamingEngine, StreamingLanguages, TickTimes, TickTimesObserver,
};
use ot_engine_live::asr::window::SpeechPoll;
use ot_engine_live::asr::{AsrSession, AsrSessionCfg, LanguageCover, LiveAsr};
use ot_engine_live::clock::SessionTime;
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::{BusyReason, Captions, LiveEngineKind, ServerEvent};
use ot_engine_live::ring::PcmRing;
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::{SlotLease, SlotTable};

/// 0.25 s chunks: the engine ticks four times a second.
const CHUNK: usize = 4_000;

struct FakeStream {
    open: Arc<AtomicUsize>,
    buffered: usize,
    finished: bool,
    words: Vec<Token>,
}

impl Drop for FakeStream {
    fn drop(&mut self) {
        self.open.fetch_sub(1, Ordering::SeqCst);
    }
}

/// A session's claim on the fake: counted while the session lives.
struct Claim(Arc<AtomicUsize>);

impl Drop for Claim {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

#[derive(Default)]
struct Fake {
    /// Sessions holding the model.
    held: Arc<AtomicUsize>,
    open: Arc<AtomicUsize>,
    cap: usize,
    /// For each `process` call, how many chunks each stream of it encoded.
    calls: Mutex<Vec<Vec<usize>>>,
    /// The lookahead of every model made, in order.
    made: Mutex<Vec<u32>>,
    /// The language prompt of every stream opened, in order.
    prompts: Mutex<Vec<Option<String>>>,
}

/// The fake as the engine holds it, at one lookahead; the test keeps another handle to read what
/// it did.
struct Model {
    fake: Arc<Fake>,
    chunk: usize,
}

impl std::ops::Deref for Model {
    type Target = Fake;
    fn deref(&self) -> &Fake {
        &self.fake
    }
}

/// The fake's chunk at `lookahead`: [`CHUNK`] at the default 6, twice that at 13.
fn chunk(lookahead: u32) -> usize {
    if lookahead == 13 { 2 * CHUNK } else { CHUNK }
}

impl StreamingBackend for Model {
    type Stream = FakeStream;
    type Hold = Claim;
    fn model(&self) -> &str {
        "fake-streaming"
    }
    fn chunk_samples(&self) -> usize {
        self.chunk
    }
    fn hold(&self) -> Result<Claim, LiveError> {
        if self.held.load(Ordering::SeqCst) >= self.cap {
            return Err(LiveError::Busy(BusyReason::LiveSlots));
        }
        self.held.fetch_add(1, Ordering::SeqCst);
        Ok(Claim(Arc::clone(&self.held)))
    }
    fn open_stream(&self, _hold: &Claim, prompt: Option<&str>) -> Result<FakeStream, LiveError> {
        self.prompts.lock().unwrap().push(prompt.map(str::to_owned));
        self.open.fetch_add(1, Ordering::SeqCst);
        Ok(FakeStream {
            open: Arc::clone(&self.open),
            buffered: 0,
            finished: false,
            words: Vec::new(),
        })
    }
    fn push(&self, stream: &mut FakeStream, audio: &[f32]) -> Result<(), LiveError> {
        stream.buffered += audio.len();
        Ok(())
    }
    fn finish(&self, stream: &mut FakeStream) -> Result<(), LiveError> {
        stream.finished = true;
        Ok(())
    }
    fn process(&self, streams: &mut [&mut FakeStream]) -> Result<usize, LiveError> {
        let mut ran = Vec::with_capacity(streams.len());
        for s in streams.iter_mut() {
            let mut n = 0;
            while s.buffered >= self.chunk || (s.finished && s.buffered > 0) {
                let at = s.words.len() as f64 * 0.25;
                s.words.push(Token {
                    text: format!(" w{}", s.words.len()),
                    start_s: at,
                    end_s: at + 0.2,
                    confidence: 1.0,
                });
                s.buffered = s.buffered.saturating_sub(self.chunk);
                n += 1;
            }
            ran.push(n);
        }
        let total = ran.iter().sum();
        self.calls.lock().unwrap().push(ran);
        Ok(total)
    }
    fn tokens(&self, stream: &FakeStream) -> Vec<Token> {
        stream.words.clone()
    }
    fn failed(&self, _stream: &FakeStream) -> bool {
        false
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
    fake: Arc<Fake>,
    engine: StreamingEngine<Model>,
    voice: Voice,
    slots: SlotTable<LiveEngineKind>,
}

fn rig(cap: usize) -> Rig {
    rig_in(cap, StreamingLanguages::Single(LanguageCover::only(["en"])))
}

fn rig_in(cap: usize, languages: StreamingLanguages) -> Rig {
    rig_observed(cap, languages, None)
}

fn rig_observed(
    cap: usize,
    languages: StreamingLanguages,
    observe: Option<TickTimesObserver>,
) -> Rig {
    let fake = Arc::new(Fake {
        cap,
        ..Fake::default()
    });
    let voice = Voice::default();
    let v = voice.clone();
    let speech: SpeechFactory = Arc::new(move || Ok(Box::new(v.clone())));
    let made = Arc::clone(&fake);
    let engine = StreamingEngine::start(
        Box::new(move |lookahead| {
            made.made.lock().unwrap().push(lookahead);
            Ok(Model {
                fake: Arc::clone(&made),
                chunk: chunk(lookahead),
            })
        }),
        Lookaheads {
            default: 6,
            offered: vec![1, 6, 13],
            timing_offsets_ms: std::collections::BTreeMap::new(),
        },
        languages,
        speech,
        observe,
    )
    .unwrap();
    Rig {
        fake,
        engine,
        voice,
        slots: SlotTable::new(
            [(LiveEngineKind::NvidiaStreaming, 8)],
            Duration::from_secs(30),
        ),
    }
}

struct Sess {
    ring: Arc<PcmRing>,
    sink: EventSink,
    asr: Box<dyn AsrSession>,
    _lease: SlotLease<LiveEngineKind>,
}

impl Sess {
    /// Writes `samples` of audio after what the ring holds and tells the session.
    fn audio(&mut self, samples: usize) {
        let end = self.ring.end();
        self.ring
            .write(end, &vec![100; samples], Instant::now())
            .unwrap();
        self.asr.on_audio(&self.ring, SessionTime(self.ring.end()));
    }
}

fn open(rig: &Rig, id: &str) -> Result<Sess, LiveError> {
    open_at(rig, id, None)
}

fn open_at(rig: &Rig, id: &str, lookahead: Option<u32>) -> Result<Sess, LiveError> {
    open_with(rig, id, lookahead, "en")
}

fn open_with(
    rig: &Rig,
    id: &str,
    lookahead: Option<u32>,
    language: &str,
) -> Result<Sess, LiveError> {
    let ring = Arc::new(PcmRing::new(16_000 * 60));
    let sink = EventSink::new();
    let lease = rig
        .slots
        .reserve(LiveEngineKind::NvidiaStreaming, id, Instant::now())
        .unwrap();
    let cfg = AsrSessionCfg {
        session_uuid: id.into(),
        language: language.into(),
        lookahead_ms: 560,
        lookahead,
        captions: Captions::Live,
        sink: sink.clone(),
        ring: Arc::clone(&ring),
    };
    let asr = rig.engine.open(&cfg, &lease)?;
    Ok(Sess {
        ring,
        sink,
        asr,
        _lease: lease,
    })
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

fn finals(events: &[ServerEvent]) -> Vec<String> {
    events
        .iter()
        .filter_map(|e| match e {
            ServerEvent::Final { words, eou, .. } => Some(format!(
                "{}{}",
                words
                    .iter()
                    .map(|w| w.w.as_str())
                    .collect::<Vec<_>>()
                    .join(" "),
                if *eou { ":eou" } else { "" }
            )),
            _ => None,
        })
        .collect()
}

fn has_partial(text: &str) -> impl Fn(&[ServerEvent]) -> bool + '_ {
    move |events| {
        events
            .iter()
            .any(|e| matches!(e, ServerEvent::Partial { text: t, .. } if t == text))
    }
}

fn wait_for(what: impl Fn() -> bool) {
    let give_up = Instant::now() + Duration::from_secs(5);
    while !what() {
        assert!(Instant::now() < give_up, "timed out");
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn every_session_with_audio_shares_one_process_call_per_tick() {
    let rig = rig(8);
    let mut sessions: Vec<Sess> = (0..3)
        .map(|i| open(&rig, &format!("s{i}")).unwrap())
        .collect();
    let idle = open(&rig, "idle").unwrap();
    for s in &mut sessions {
        s.audio(CHUNK);
    }
    for s in &sessions {
        collect_until(&s.sink, has_partial("w0"));
    }
    let calls = rig.fake.calls.lock().unwrap().clone();
    assert_eq!(rig.engine.process_calls() as usize, calls.len());
    assert_eq!(
        calls.iter().map(Vec::len).sum::<usize>(),
        3,
        "three streams took audio and each was in a call once: {calls:?}"
    );
    assert_eq!(calls[0], [1, 1, 1], "one call for the tick: {calls:?}");
    assert!(
        idle.sink.drain().is_empty(),
        "a session without audio is not in the batch"
    );
}

#[test]
fn a_tick_is_reported_by_phase_only_when_its_call_ran_a_chunk() {
    let seen: Arc<Mutex<Vec<TickTimes>>> = Arc::default();
    let record = Arc::clone(&seen);
    let rig = rig_observed(
        8,
        StreamingLanguages::Single(LanguageCover::only(["en"])),
        Some(Arc::new(move |t: &TickTimes| {
            record.lock().unwrap().push(*t)
        })),
    );
    let mut s = open(&rig, "s").unwrap();
    // Half a chunk: the tick calls `process`, which runs no chunk.
    s.audio(CHUNK / 2);
    wait_for(|| rig.engine.process_calls() >= 1);
    assert!(
        seen.lock().unwrap().is_empty(),
        "a call that ran no chunk measured nothing: {:?}",
        seen.lock().unwrap()
    );
    s.audio(CHUNK - CHUNK / 2);
    collect_until(&s.sink, has_partial("w0"));
    wait_for(|| !seen.lock().unwrap().is_empty());
    let seen = seen.lock().unwrap().clone();
    assert_eq!(seen.len(), 1, "{seen:?}");
    assert_eq!(seen[0].chunks, 1);
}

#[test]
fn a_session_three_chunks_behind_catches_up_in_the_same_call_as_an_on_time_one() {
    let rig = rig(8);
    let mut late = open(&rig, "late").unwrap();
    let mut on_time = open(&rig, "on-time").unwrap();
    late.audio(3 * CHUNK);
    on_time.audio(CHUNK);
    let got = collect_until(&late.sink, has_partial("w2"));
    assert_eq!(finals(&got), ["w0 w1"]);
    collect_until(&on_time.sink, has_partial("w0"));
    assert_eq!(rig.fake.calls.lock().unwrap()[0], [3, 1]);
}

#[test]
fn a_speech_end_flushes_the_utterance_with_eou_and_the_next_audio_opens_a_new_stream() {
    let rig = rig(8);
    let mut s = open(&rig, "s").unwrap();
    s.audio(2 * CHUNK);
    let mut got = collect_until(&s.sink, has_partial("w1"));
    *rig.voice.0.lock().unwrap() = SpeechPoll {
        started_at: None,
        ended_at: Some(SessionTime(2 * CHUNK as u64)),
    };
    s.audio(CHUNK);
    got.extend(collect_until(&s.sink, |e| {
        finals(e).iter().any(|f| f.ends_with(":eou"))
    }));
    assert_eq!(finals(&got), ["w0", "w1:eou"]);
    // The audio after the end went to a new stream: a new utterance from its own origin.
    let got = collect_until(&s.sink, has_partial("w0"));
    let start = got.iter().find_map(|e| match e {
        ServerEvent::Partial { utt, words, .. } => Some((*utt, words[0].start)),
        _ => None,
    });
    assert_eq!(start, Some((1, 0.5)));
    assert_eq!(rig.fake.open.load(Ordering::SeqCst), 1);
}

#[test]
fn a_rule_three_cut_keeps_the_stream() {
    let rig = rig(8);
    let mut s = open(&rig, "s").unwrap();
    s.audio(CHUNK);
    collect_until(&s.sink, has_partial("w0"));
    let at = SessionTime(CHUNK as u64);
    *rig.voice.0.lock().unwrap() = SpeechPoll {
        started_at: Some(at),
        ended_at: Some(at),
    };
    s.audio(CHUNK);
    let got = collect_until(&s.sink, has_partial("w1"));
    assert_eq!(finals(&got), ["w0"], "no eou: the utterance goes on");
}

#[test]
fn stop_flushes_with_eou_and_frees_the_stream_and_a_dropped_session_frees_it_too() {
    let rig = rig(8);
    let mut s = open(&rig, "s").unwrap();
    s.audio(CHUNK + CHUNK / 2);
    collect_until(&s.sink, has_partial("w0"));
    s.asr.on_stop();
    let got = collect_until(&s.sink, |e| finals(e).iter().any(|f| f.ends_with(":eou")));
    assert_eq!(
        finals(&got),
        ["w0 w1:eou"],
        "the half chunk is encoded at the stop"
    );
    drop(s);
    wait_for(|| rig.fake.open.load(Ordering::SeqCst) == 0);

    let mut gone = open(&rig, "gone").unwrap();
    gone.audio(CHUNK);
    collect_until(&gone.sink, has_partial("w0"));
    drop(gone);
    wait_for(|| rig.fake.open.load(Ordering::SeqCst) == 0);
}

#[tokio::test]
async fn a_stopped_session_is_flushed_once_its_last_final_is_in_the_sink() {
    let rig = rig(8);
    let mut s = open(&rig, "s").unwrap();
    s.audio(CHUNK + CHUNK / 2);
    s.asr.on_stop();
    tokio::time::timeout(Duration::from_secs(5), s.asr.stopped())
        .await
        .expect("the session flushes");
    let sent: Vec<ServerEvent> = s.sink.drain().into_iter().map(|f| f.event).collect();
    assert!(
        finals(&sent).iter().any(|f| f.ends_with(":eou")),
        "the eou final is queued before the flush resolves: {sent:?}"
    );
}

#[test]
fn a_session_claims_the_model_at_open_and_opens_its_stream_with_its_first_audio() {
    let rig = rig(8);
    let mut s = open(&rig, "s").unwrap();
    assert_eq!(rig.fake.held.load(Ordering::SeqCst), 1);
    std::thread::sleep(Duration::from_millis(600));
    assert_eq!(
        rig.fake.open.load(Ordering::SeqCst),
        0,
        "no stream before audio: a model loaded on demand loads on the tick thread"
    );
    s.audio(CHUNK);
    collect_until(&s.sink, has_partial("w0"));
    assert_eq!(rig.fake.open.load(Ordering::SeqCst), 1);
    drop(s);
    wait_for(|| rig.fake.held.load(Ordering::SeqCst) == 0);
}

#[test]
fn a_model_with_every_stream_open_is_busy_and_only_english_is_served() {
    let rig = rig(1);
    let _first = open(&rig, "a").unwrap();
    assert!(matches!(
        open(&rig, "b").map(|_| ()),
        Err(LiveError::Busy(BusyReason::LiveSlots))
    ));
    assert!(rig.engine.serves("en") && rig.engine.serves("en-GB"));
    assert!(!rig.engine.serves("de") && !rig.engine.serves("auto"));
    assert!(
        rig.fake.prompts.lock().unwrap().iter().all(Option::is_none),
        "a single-language model opens its streams without a prompt"
    );
    assert_eq!(rig.engine.kind(), LiveEngineKind::NvidiaStreaming);
    assert_eq!(rig.engine.info().tick_ms, 250);
}

#[test]
fn a_session_runs_at_the_lookahead_it_asks_for_on_a_model_made_for_it() {
    let rig = rig(8);
    assert_eq!(
        *rig.fake.made.lock().unwrap(),
        [6],
        "the default is made at start"
    );
    let mut default = open(&rig, "default").unwrap();
    let mut wide = open_at(&rig, "wide", Some(13)).unwrap();
    let mut wide_too = open_at(&rig, "wide-too", Some(13)).unwrap();
    assert_eq!(
        *rig.fake.made.lock().unwrap(),
        [6, 13],
        "a lookahead is made once, on first use"
    );
    let cfg = |lookahead| AsrSessionCfg {
        session_uuid: "info".into(),
        language: "en".into(),
        lookahead_ms: 560,
        lookahead,
        captions: Captions::Live,
        sink: EventSink::new(),
        ring: Arc::new(PcmRing::new(16_000)),
    };
    assert_eq!(rig.engine.session_info(&cfg(Some(13))).tick_ms, 500);
    assert_eq!(rig.engine.session_info(&cfg(None)).tick_ms, 250);

    default.audio(CHUNK);
    wide.audio(2 * CHUNK);
    wide_too.audio(2 * CHUNK);
    collect_until(&default.sink, has_partial("w0"));
    collect_until(&wide.sink, has_partial("w0"));
    collect_until(&wide_too.sink, has_partial("w0"));
    let calls = rig.fake.calls.lock().unwrap().clone();
    assert!(
        calls.contains(&vec![1]) && calls.contains(&vec![1, 1]),
        "one call per lookahead's tick, its sessions together: {calls:?}"
    );

    assert!(matches!(
        open_at(&rig, "narrowest", Some(0)).map(|_| ()),
        Err(LiveError::Failed(_))
    ));
    // What the socket checks before it takes a slot: the offered lookaheads, and no other.
    assert!([1, 6, 13].iter().all(|l| rig.engine.offers_lookahead(*l)));
    assert!(!rig.engine.offers_lookahead(0) && !rig.engine.offers_lookahead(3));
    assert_eq!(
        *rig.fake.made.lock().unwrap(),
        [6, 13],
        "an unoffered one is never made"
    );
}

#[test]
fn a_multilingual_model_opens_each_stream_in_the_prompt_its_language_resolves_to() {
    let locales = Locales::new(
        ["en-US", "de-DE", "pt-BR", "pt-PT"],
        [("pt", "pt-PT")],
        true,
    );
    let rig = rig_in(8, StreamingLanguages::Prompted(locales));
    assert!(rig.engine.serves("de-AT") && rig.engine.serves("auto"));
    assert!(!rig.engine.serves("ja"));
    for (language, prompt) in [
        ("de", "de-DE"),
        ("pt-br", "pt-BR"),
        ("pt", "pt-PT"),
        ("auto", "auto"),
    ] {
        let mut session = open_with(&rig, language, None, language).unwrap();
        session.audio(CHUNK);
        collect_until(&session.sink, has_partial("w0"));
        assert_eq!(
            rig.fake.prompts.lock().unwrap().last(),
            Some(&Some(prompt.to_owned())),
            "{language}"
        );
    }
    assert!(matches!(
        open_with(&rig, "ja", None, "ja").map(|_| ()),
        Err(LiveError::Failed(_))
    ));
}
