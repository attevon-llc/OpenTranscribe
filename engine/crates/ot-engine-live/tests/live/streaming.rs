//! The streaming engine end to end on a fake model: a real ring, sink and tick thread. The fake
//! emits one word per chunk of audio it encodes, as scriptrs' `process` does it: every chunk a
//! stream has audio for, one chunk per stream per batch.

use crate::common::collect_until;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use ot_engine_asr::parakeet::words::Token;
use ot_engine_live::asr::locales::Locales;
use ot_engine_live::asr::redecode::{SpeechFactory, SpeechSource};
use ot_engine_live::asr::stream_trigger::TickTiming;
use ot_engine_live::asr::streaming::{
    Lookaheads, StreamingBackend, StreamingEngine, StreamingLanguages, TickSettings, TickTimes,
    TickTimesObserver,
};
use ot_engine_live::asr::window::SpeechPoll;
use ot_engine_live::asr::{AsrSession, AsrSessionCfg, LanguageCover, LiveAsr};
use ot_engine_live::clock::SessionTime;
use ot_engine_live::error::LiveError;
use ot_engine_live::protocol::{BusyReason, Captions, DegradedWhat, LiveEngineKind, ServerEvent};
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
    /// Opens refused as "the model is loading" before the next one succeeds.
    loading: AtomicUsize,
    /// While set, `process` blocks (a stalled device).
    stalled: Mutex<bool>,
    unstall: Condvar,
    /// A `process` call is blocked on `stalled`.
    in_stall: AtomicBool,
    /// Each room check beside the chosen models: the chunk of the model asked about, and them.
    beside: Mutex<Vec<(usize, Vec<String>)>>,
    /// While set, a session's wait for the model fails (the load failed).
    load_fails: AtomicBool,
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
    fn has_room_beside(&self, chosen: &[String]) -> bool {
        self.beside
            .lock()
            .unwrap()
            .push((self.chunk, chosen.to_vec()));
        true
    }
    fn loaded(&self, _hold: &Claim) -> ot_engine_live::asr::LoadWait {
        let fails = self.load_fails.load(Ordering::SeqCst);
        Box::pin(async move {
            if fails {
                Err(LiveError::Failed("the load failed".into()))
            } else {
                Ok(())
            }
        })
    }
    fn open_stream(&self, _hold: &Claim, prompt: Option<&str>) -> Result<FakeStream, LiveError> {
        if self
            .loading
            .fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| n.checked_sub(1))
            .is_ok()
        {
            return Err(LiveError::Busy(BusyReason::ModelLoading));
        }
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
        let mut stalled = self.stalled.lock().unwrap();
        while *stalled {
            self.in_stall.store(true, Ordering::SeqCst);
            stalled = self.unstall.wait(stalled).unwrap();
        }
        self.in_stall.store(false, Ordering::SeqCst);
        drop(stalled);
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
    rig_full(cap, languages, TickTiming::default(), None)
}

fn rig_observed(
    cap: usize,
    languages: StreamingLanguages,
    observe: Option<TickTimesObserver>,
) -> Rig {
    rig_full(cap, languages, TickTiming::default(), observe)
}

fn rig_with(cap: usize, languages: StreamingLanguages, timing: TickTiming) -> Rig {
    rig_full(cap, languages, timing, None)
}

fn rig_full(
    cap: usize,
    languages: StreamingLanguages,
    timing: TickTiming,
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
        TickSettings { timing, observe },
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
        whisper_model: None,
        parakeet_model: None,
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
fn sessions_whose_chunks_complete_together_share_one_process_call() {
    let rig = rig(8);
    let mut sessions: Vec<Sess> = (0..3)
        .map(|i| open(&rig, &format!("s{i}")).unwrap())
        .collect();
    let idle = open(&rig, "idle").unwrap();
    for s in &mut sessions {
        s.audio(CHUNK / 2);
    }
    // Every stream is open and none is ready; the chunks then complete within the batching
    // window of the first, so they share its call.
    wait_for(|| rig.fake.open.load(Ordering::SeqCst) == 3);
    for s in &mut sessions {
        s.audio(CHUNK / 2);
    }
    for s in &sessions {
        collect_until(&s.sink, has_partial("w0"));
    }
    let calls = rig.fake.calls.lock().unwrap().clone();
    assert_eq!(rig.engine.process_calls() as usize, calls.len());
    let with_chunks: Vec<&Vec<usize>> = calls
        .iter()
        .filter(|c| c.iter().sum::<usize>() > 0)
        .collect();
    assert_eq!(
        with_chunks,
        [&vec![1, 1, 1]],
        "one call for the three chunks: {calls:?}"
    );
    assert!(
        idle.sink.drain().is_empty(),
        "a session without audio is not in the batch"
    );
}

/// A chunk is processed when it is complete, not at the next turn of a free-running timer: the
/// engine starts its thread one chunk length before this audio arrives, so a timer would make the
/// partial wait about that long.
#[test]
fn a_complete_chunk_is_processed_when_it_is_ready_not_at_the_next_tick() {
    let rig = rig(8);
    let mut s = open(&rig, "s").unwrap();
    let sent = Instant::now();
    s.audio(CHUNK);
    collect_until(&s.sink, has_partial("w0"));
    let waited = sent.elapsed();
    assert!(
        waited < Duration::from_millis(120),
        "the only open stream's complete chunk waited {waited:?} (a 250 ms tick)"
    );
}

/// A chunk complete while another open stream is still filling waits the batching window for it,
/// not a chunk length; with no window it runs at once.
#[test]
fn a_complete_chunk_waits_only_the_batching_window_for_a_stream_still_filling() {
    for (window_ms, at_least, under) in [(150, 120, 400), (0, 0, 100)] {
        let timing = TickTiming {
            batch_window: Duration::from_millis(window_ms),
            ..TickTiming::default()
        };
        let rig = rig_with(
            8,
            StreamingLanguages::Single(LanguageCover::only(["en"])),
            timing,
        );
        let mut filling = open(&rig, "filling").unwrap();
        let mut s = open(&rig, "s").unwrap();
        filling.audio(CHUNK / 2);
        // Let the half chunk reach its stream: it is now an open stream that is not ready.
        wait_for(|| rig.fake.open.load(Ordering::SeqCst) == 1);
        let sent = Instant::now();
        s.audio(CHUNK);
        collect_until(&s.sink, has_partial("w0"));
        let waited = sent.elapsed();
        assert!(
            waited >= Duration::from_millis(at_least) && waited < Duration::from_millis(under),
            "window {window_ms} ms: the complete chunk waited {waited:?}"
        );
    }
}

/// Audio that arrives while the model is still loading (the claim started the load elsewhere)
/// waits for it: no chunk of it is lost.
#[test]
fn audio_that_arrives_while_the_model_loads_waits_for_it() {
    let rig = rig(8);
    rig.fake.loading.store(3, Ordering::SeqCst);
    let mut s = open(&rig, "s").unwrap();
    s.audio(CHUNK);
    wait_for(|| rig.fake.loading.load(Ordering::SeqCst) == 0);
    s.audio(CHUNK);
    let got = collect_until(&s.sink, has_partial("w1"));
    assert_eq!(finals(&got), ["w0"], "the first chunk was kept: {got:?}");
}

/// A round of the thread that runs past the deadline (a device that stalls in `process`) is
/// reported once to every session it holds up, and the next late round is reported again.
#[test]
fn a_round_past_the_deadline_tells_its_sessions_their_partials_are_late() {
    let timing = TickTiming {
        deadline: Duration::from_millis(100),
        ..TickTiming::default()
    };
    let rig = rig_with(
        8,
        StreamingLanguages::Single(LanguageCover::only(["en"])),
        timing,
    );
    let mut a = open(&rig, "a").unwrap();
    let mut b = open(&rig, "b").unwrap();
    let late = |sink: &EventSink| {
        sink.drain()
            .into_iter()
            .filter(|f| {
                matches!(
                    f.event,
                    ServerEvent::Degraded {
                        what: DegradedWhat::PartialsSkipped,
                        ..
                    }
                )
            })
            .count()
    };
    *rig.fake.stalled.lock().unwrap() = true;
    a.audio(CHUNK);
    b.audio(CHUNK);
    wait_for(|| rig.fake.in_stall.load(Ordering::SeqCst));
    std::thread::sleep(Duration::from_millis(150));
    a.audio(CHUNK / 4);
    a.audio(CHUNK / 4);
    b.audio(CHUNK / 4);
    let reported = (late(&a.sink), late(&b.sink));
    // Released before any assertion: a failed one must not leave the thread blocked.
    *rig.fake.stalled.lock().unwrap() = false;
    rig.fake.unstall.notify_all();
    assert_eq!(
        reported,
        (1, 1),
        "one report per late round, to each session"
    );
    collect_until(&a.sink, has_partial("w0"));
    a.audio(CHUNK / 4);
    assert_eq!(late(&a.sink), 0, "a round in time is not reported");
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
    late.audio(CHUNK / 2);
    on_time.audio(CHUNK / 2);
    wait_for(|| rig.fake.open.load(Ordering::SeqCst) == 2);
    late.audio(2 * CHUNK + CHUNK / 2);
    on_time.audio(CHUNK / 2);
    let got = collect_until(&late.sink, has_partial("w2"));
    assert_eq!(finals(&got), ["w0 w1"]);
    collect_until(&on_time.sink, has_partial("w0"));
    let calls = rig.fake.calls.lock().unwrap().clone();
    let first = calls.iter().find(|c| c.iter().sum::<usize>() > 0);
    assert_eq!(first, Some(&vec![3, 1]), "{calls:?}");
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
    // The end and the next utterance's first chunk may arrive in one round.
    let next_utt = |e: &ServerEvent| matches!(e, ServerEvent::Partial { utt: 1, .. });
    got.extend(collect_until(&s.sink, |e| {
        finals(e).iter().any(|f| f.ends_with(":eou")) && e.iter().any(next_utt)
    }));
    assert_eq!(finals(&got), ["w0", "w1:eou"]);
    // The audio after the end went to a new stream: a new utterance from its own origin.
    let start = got.iter().find_map(|e| match e {
        ServerEvent::Partial { utt: 1, words, .. } => Some((1, words[0].start)),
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
        whisper_model: None,
        parakeet_model: None,
        sink: EventSink::new(),
        ring: Arc::new(PcmRing::new(16_000)),
    };
    assert_eq!(rig.engine.session_info(&cfg(Some(13))).tick_ms, 500);
    assert_eq!(rig.engine.session_info(&cfg(None)).tick_ms, 250);

    default.audio(CHUNK);
    // Both wide streams open before either chunk completes, so the two share one call.
    wide.audio(CHUNK);
    wide_too.audio(CHUNK);
    wait_for(|| rig.fake.open.load(Ordering::SeqCst) == 3);
    wide.audio(CHUNK);
    wide_too.audio(CHUNK);
    collect_until(&default.sink, has_partial("w0"));
    collect_until(&wide.sink, has_partial("w0"));
    collect_until(&wide_too.sink, has_partial("w0"));
    let calls = rig.fake.calls.lock().unwrap().clone();
    assert!(
        calls.contains(&vec![1]) && calls.contains(&vec![1, 1]),
        "one call per lookahead's chunk, its sessions together: {calls:?}"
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

/// A session is placed on the model of its own lookahead, beside the chosen offline model it
/// names, and the session opener can wait for that model: a load that fails is reported so the
/// session runs on Whisper instead.
#[tokio::test]
async fn the_room_asked_for_is_the_sessions_lookaheads_model_and_its_load_is_waited_for() {
    let rig = rig(4);
    let chosen = ["whisper-small".to_owned()];
    let ask = ot_engine_live::asr::RoomAsk {
        language: "en",
        lookahead: Some(13),
        chosen: &chosen,
    };
    assert!(rig.engine.has_room_for(&ask));
    assert_eq!(
        *rig.fake.beside.lock().unwrap(),
        [(2 * CHUNK, chosen.to_vec())]
    );
    let mut ok = open(&rig, "s1").unwrap();
    assert!(ok.asr.loaded().await.is_ok());
    rig.fake.load_fails.store(true, Ordering::SeqCst);
    let mut failed = open(&rig, "s2").unwrap();
    assert!(failed.asr.loaded().await.is_err());
}
