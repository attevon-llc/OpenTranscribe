//! [`StreamingEngine`]: live captions on a cache-aware streaming model, NVIDIA's
//! Nemotron Speech Streaming on scriptrs' `StreamingModel` in the engine.
//!
//! Served the way Triton serves a stateful model with the Direct strategy: each session holds one
//! model stream (its encoder caches and decoder state stay on the device) for its life, and one
//! OS thread ticks every chunk length. A tick pushes the audio each session received since the
//! last one into its stream and calls [`StreamingBackend::process`] **once** for every stream that
//! took audio, which encodes one chunk per stream per batch and loops until every stream is
//! caught up (scriptrs' `process`), so a late session catches up without a call of its own. Then
//! each session's tokens become events ([`super::stream_words`]).
//!
//! A session claims the model when it opens ([`StreamingBackend::hold`], which never blocks) and
//! opens its stream on the tick thread with its first audio, so a model loaded on demand loads
//! there and not on the session task; the claim keeps it loaded until the session ends.
//!
//! A stream ends, and the session's next audio opens a fresh one, at a speech end of the shared
//! endpointer (its silence rule: the stream's transcript is decoded from its
//! start on every read, so a stream is kept to one utterance), at audio the ring lost (the stream's
//! clock would no longer be the session's), and at the session's stop. A rule-3 cut of a long
//! utterance (an end and a start at one sample) does not end the stream: restarting mid-speech
//! would drop the encoder's left context.
//!
//! A multilingual model opens each stream in a language prompt ([`StreamingLanguages::Prompted`]):
//! the session's language resolved to one of the model's locale tags, or `auto`
//! ([`super::locales::Locales`]), fixed when the session opens.
//!
//! A session may ask for its lookahead (`start.lookahead`, encoder frames): the chunk length is
//! fixed when a model loads, so each lookahead in use is its own model and tick thread
//! ([`Lookaheads`]), made the first time a session asks for it.
//!
//! Docs: <https://docs.rs/scriptrs/0.5.1/scriptrs/struct.StreamingModel.html> (`process`, `Stream`),
//! <https://github.com/triton-inference-server/server/blob/main/docs/user_guide/implicit_state_management.md#scheduling-strategies>.

use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use ot_engine_asr::parakeet::words::Token;
use tokio::sync::Notify;

use super::locales::Locales;
use super::redecode::{SpeechFactory, SpeechSource};
use super::stream_words::StreamWords;
use super::{AsrInfo, AsrSession, AsrSessionCfg, LanguageCover, LiveAsr, StopFlush};
use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::protocol::{Captions, CommitPolicy, LatencyClass, LiveEngineKind, SAMPLE_RATE};
use crate::ring::PcmRing;
use crate::sink::EventSink;
use crate::slots::SlotLease;

/// The model the engine runs: scriptrs' `StreamingModel` in the server, a fake in tests.
pub trait StreamingBackend: Send + Sync + 'static {
    /// One session's stream (its device state).
    type Stream: Send + 'static;
    /// What a session holds on the model for its whole life, between its streams too: a model
    /// loaded on demand stays loaded while any session holds it.
    type Hold: Send + 'static;
    /// The model id `ready` reports.
    fn model(&self) -> &str;
    /// Audio samples (16 kHz) of one chunk: the engine ticks once per chunk.
    fn chunk_samples(&self) -> usize;
    /// Claims the model for a session as it opens, without loading it. Called from the session
    /// task: must not block.
    ///
    /// # Errors
    ///
    /// [`LiveError::Busy`] when the model cannot take the session (every slot taken, or a card
    /// that can never hold the model), [`LiveError::Failed`] otherwise.
    fn hold(&self) -> Result<Self::Hold, LiveError>;
    /// Opens a stream for a session holding `hold`, in the language prompt `prompt` (a
    /// multilingual model's locale tag or `auto`; `None` for a single-language model), loading
    /// the model first when it is not loaded. Called only from the tick thread, which may block
    /// on the load.
    ///
    /// # Errors
    ///
    /// [`LiveError::Busy`] when every stream of the model is open, [`LiveError::Failed`] otherwise
    /// (a prompt the model does not have).
    fn open_stream(
        &self,
        hold: &Self::Hold,
        prompt: Option<&str>,
    ) -> Result<Self::Stream, LiveError>;
    /// Appends mono 16 kHz audio in [-1, 1].
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] for a failed stream.
    fn push(&self, stream: &mut Self::Stream, audio: &[f32]) -> Result<(), LiveError>;
    /// Marks the end of the stream's audio.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] for a failed stream.
    fn finish(&self, stream: &mut Self::Stream) -> Result<(), LiveError>;
    /// Encodes and decodes every chunk the streams have audio for, in batches of one chunk per
    /// stream; returns how many chunks ran.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`]; the streams a failed batch left unusable report [`Self::failed`].
    fn process(&self, streams: &mut [&mut Self::Stream]) -> Result<usize, LiveError>;
    /// The stream's tokens so far, times in seconds from its start.
    fn tokens(&self, stream: &Self::Stream) -> Vec<Token>;
    /// Whether a failed batch left the stream unable to continue.
    fn failed(&self, stream: &Self::Stream) -> bool;
}

/// Told one latency of a live engine (a re-decode window's wait for its answer).
pub type TickObserver = Arc<dyn Fn(Duration) + Send + Sync>;

/// What one tick whose `process` call ran at least one chunk spent, by phase.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TickTimes {
    /// Moving each session's new audio into its stream (a stream opened on the way included).
    pub feed: Duration,
    /// The one `process` call.
    pub process: Duration,
    /// Reading each stream's tokens and sending its events.
    pub answer: Duration,
    /// Chunks the call ran.
    pub chunks: usize,
}

/// Told every tick that ran a chunk (`ot_engine_live_tick_seconds`, `_tick_chunks`,
/// `_chunk_latency_seconds`); a tick whose call ran none measured no chunk and is not told.
pub type TickTimesObserver = Arc<dyn Fn(&TickTimes) + Send + Sync>;

/// What a session hands its stream between ticks.
#[derive(Debug)]
enum Piece {
    /// Samples from session sample `start` on.
    Audio { start: u64, samples: Vec<f32> },
    /// The stream ends here: a speech end or a gap.
    Cut,
    /// The session stopped.
    Stop,
}

struct SessionShared {
    uuid: String,
    sink: EventSink,
    mailbox: Mutex<VecDeque<Piece>>,
    /// The session is gone (dropped): its stream is dropped without a flush.
    closed: AtomicBool,
    /// The tick thread has sent the session's last events after a stop.
    flushed: AtomicBool,
    /// Woken when `flushed` is set.
    flush_done: Notify,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// How a slot's stream leaves this tick.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Ending {
    Open,
    Cut,
    Stop,
}

/// One session as the tick thread holds it.
struct Slot<S, H> {
    shared: Arc<SessionShared>,
    /// The session's claim on the model, held until the slot is dropped.
    hold: H,
    /// The language prompt every stream of the session opens in.
    prompt: Option<String>,
    stream: Option<S>,
    words: StreamWords,
    /// Session sample of the current stream's first sample, and of the sample after its last.
    origin: Option<u64>,
    end: u64,
    backlog: VecDeque<Piece>,
    ending: Ending,
    stopped: bool,
}

struct Inbox<S, H> {
    new: Vec<Slot<S, H>>,
    closed: bool,
}

struct Engine<B: StreamingBackend> {
    backend: B,
    inbox: Mutex<Inbox<B::Stream, B::Hold>>,
    wake: Condvar,
    tick: Duration,
    calls: AtomicU64,
    observe: Option<TickTimesObserver>,
}

impl<B: StreamingBackend> Engine<B> {
    fn work(&self) {
        let mut slots: Vec<Slot<B::Stream, B::Hold>> = Vec::new();
        let mut next = Instant::now() + self.tick;
        loop {
            {
                let mut inbox = lock(&self.inbox);
                loop {
                    if inbox.closed {
                        return;
                    }
                    let now = Instant::now();
                    if now >= next {
                        break;
                    }
                    inbox = self
                        .wake
                        .wait_timeout(inbox, next - now)
                        .unwrap_or_else(PoisonError::into_inner)
                        .0;
                }
                slots.append(&mut inbox.new);
            }
            next += self.tick;
            if next < Instant::now() {
                // A tick that overran: the next one starts now rather than in a burst.
                next = Instant::now() + self.tick;
            }
            self.tick_once(&mut slots);
        }
    }

    /// One tick: feed, one `process` call, events, stream ends.
    fn tick_once(&self, slots: &mut Vec<Slot<B::Stream, B::Hold>>) {
        slots.retain(|s| !s.shared.closed.load(Ordering::Acquire));
        let began = Instant::now();
        let mut touched = vec![false; slots.len()];
        for (slot, touched) in slots.iter_mut().zip(&mut touched) {
            *touched = self.feed(slot);
        }
        let feed = began.elapsed();
        let mut batch: Vec<&mut B::Stream> = slots
            .iter_mut()
            .zip(&touched)
            .filter(|(_, t)| **t)
            .filter_map(|(s, _)| s.stream.as_mut())
            .collect();
        let mut ran = None;
        if !batch.is_empty() {
            let started = Instant::now();
            let chunks = self.backend.process(&mut batch).unwrap_or_else(|e| {
                tracing::warn!(error = %e, "live streaming batch failed");
                0
            });
            ran = Some((started.elapsed(), chunks));
            self.calls.fetch_add(1, Ordering::Relaxed);
        }
        let answering = Instant::now();
        for (slot, touched) in slots.iter_mut().zip(touched) {
            if touched {
                self.answer(slot);
            }
        }
        if let (Some(observe), Some((process, chunks @ 1..))) = (&self.observe, ran) {
            observe(&TickTimes {
                feed,
                process,
                answer: answering.elapsed(),
                chunks,
            });
        }
        for slot in slots.iter().filter(|s| s.stopped) {
            slot.shared.flushed.store(true, Ordering::Release);
            slot.shared.flush_done.notify_one();
        }
        slots.retain(|s| !s.stopped);
    }

    /// Moves the session's new pieces into its stream up to the first end; true when the stream
    /// took audio or an end (it belongs in this tick's batch).
    fn feed(&self, slot: &mut Slot<B::Stream, B::Hold>) -> bool {
        slot.backlog.extend(lock(&slot.shared.mailbox).drain(..));
        let mut touched = false;
        while let Some(piece) = slot.backlog.pop_front() {
            match piece {
                Piece::Audio { start, samples } => {
                    if slot.stream.is_none() {
                        match self.backend.open_stream(&slot.hold, slot.prompt.as_deref()) {
                            Ok(s) => slot.stream = Some(s),
                            Err(e) => {
                                tracing::warn!(error = %e, session = %slot.shared.uuid, "live stream not reopened");
                                continue;
                            }
                        }
                    }
                    if slot.origin.is_none() {
                        slot.origin = Some(start);
                        slot.words.restart(SessionTime(start).seconds());
                    }
                    if let Some(stream) = slot.stream.as_mut() {
                        if let Err(e) = self.backend.push(stream, &samples) {
                            tracing::warn!(error = %e, session = %slot.shared.uuid, "live stream push failed");
                        }
                        slot.end = start + samples.len() as u64;
                        touched = true;
                    }
                }
                Piece::Cut | Piece::Stop => {
                    slot.ending = if matches!(piece, Piece::Stop) {
                        Ending::Stop
                    } else {
                        Ending::Cut
                    };
                    if let Some(stream) = slot.stream.as_mut() {
                        if let Err(e) = self.backend.finish(stream) {
                            tracing::warn!(error = %e, session = %slot.shared.uuid, "live stream finish failed");
                        }
                        touched = true;
                    } else if slot.ending == Ending::Stop {
                        slot.stopped = true;
                    } else {
                        slot.ending = Ending::Open;
                        continue;
                    }
                    break;
                }
            }
        }
        touched
    }

    /// Sends what the stream now holds; ends the stream when this tick ended it or it failed.
    fn answer(&self, slot: &mut Slot<B::Stream, B::Hold>) {
        let Some(stream) = slot.stream.as_ref() else {
            return;
        };
        let tokens = self.backend.tokens(stream);
        let failed = self.backend.failed(stream);
        let events = if slot.ending == Ending::Open && !failed {
            slot.words.update(&tokens, SessionTime(slot.end))
        } else {
            // The stream is dropped first: its model slot is free for the next one.
            slot.stream = None;
            slot.origin = None;
            if slot.ending == Ending::Stop {
                slot.stopped = true;
            }
            slot.ending = Ending::Open;
            slot.words.end(&tokens)
        };
        for (event, at) in events {
            slot.shared.sink.emit(event, at);
        }
    }
}

/// The languages a streaming model transcribes, and how its streams open in them.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StreamingLanguages {
    /// A single-language model: its streams open without a prompt.
    Single(LanguageCover),
    /// A multilingual model: each stream opens in the prompt its session's language resolves to.
    Prompted(Locales),
}

impl StreamingLanguages {
    fn covers(&self, language: &str) -> bool {
        match self {
            Self::Single(cover) => cover.covers(language),
            Self::Prompted(locales) => locales.prompt(language).is_some(),
        }
    }

    /// The prompt a session in `language` opens its streams in: `Ok(None)` for a single-language
    /// model.
    fn prompt(&self, language: &str) -> Result<Option<String>, LiveError> {
        match self {
            Self::Single(_) => Ok(None),
            Self::Prompted(locales) => locales
                .prompt(language)
                .map(|p| Some(p.to_owned()))
                .ok_or_else(|| {
                    LiveError::Failed(format!("the model has no language prompt for `{language}`"))
                }),
        }
    }
}

/// Makes the model of one lookahead (encoder frames) the first time a session asks for it.
pub type BackendFactory<B> = Box<dyn Fn(u32) -> Result<B, LiveError> + Send + Sync>;

/// The lookaheads (encoder frames) an engine runs sessions at.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Lookaheads {
    /// A session whose `start` names none runs at this one.
    pub default: u32,
    /// Those a session may ask for; includes `default`.
    pub offered: Vec<u32>,
    /// The model's constant word-time bias at a lookahead, ms (the streaming set's
    /// `timing_offset_ms`); a lookahead not listed is not shifted.
    pub timing_offsets_ms: BTreeMap<u32, i32>,
}

impl Lookaheads {
    /// The word-time offset of a session at `lookahead` (the default for `None`), ms.
    #[must_use]
    pub fn timing_offset_ms(&self, lookahead: Option<u32>) -> i32 {
        let lookahead = lookahead.unwrap_or(self.default);
        self.timing_offsets_ms.get(&lookahead).copied().unwrap_or(0)
    }
}

/// One lookahead's model and the thread that ticks it once per its chunk.
struct Lane<B: StreamingBackend> {
    engine: Arc<Engine<B>>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

impl<B: StreamingBackend> Lane<B> {
    fn start(backend: B, observe: Option<TickTimesObserver>) -> Result<Self, LiveError> {
        let samples = u64::try_from(backend.chunk_samples().max(1)).unwrap_or(u64::MAX);
        let tick =
            Duration::from_micros(samples.saturating_mul(1_000_000) / u64::from(SAMPLE_RATE));
        let engine = Arc::new(Engine {
            backend,
            inbox: Mutex::new(Inbox {
                new: Vec::new(),
                closed: false,
            }),
            wake: Condvar::new(),
            tick,
            calls: AtomicU64::new(0),
            observe,
        });
        let thread_engine = Arc::clone(&engine);
        let worker = std::thread::Builder::new()
            .name("live-streaming".to_owned())
            .spawn(move || thread_engine.work())
            .map_err(|e| LiveError::Failed(format!("cannot start the streaming thread: {e}")))?;
        Ok(Self {
            engine,
            worker: Mutex::new(Some(worker)),
        })
    }

    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: self.engine.backend.model().to_owned(),
            tick_ms: u32::try_from(self.engine.tick.as_millis()).unwrap_or(u32::MAX),
            commit_policy: CommitPolicy::Streaming,
            latency_class: LatencyClass::Low,
        }
    }
}

impl<B: StreamingBackend> Drop for Lane<B> {
    fn drop(&mut self) {
        lock(&self.engine.inbox).closed = true;
        self.engine.wake.notify_all();
        if let Some(h) = lock(&self.worker).take() {
            // A panicked tick already lost its sessions' streams; there is nothing more to report.
            let _ = h.join();
        }
    }
}

/// A [`LiveAsr`] on a streaming model. Each lookahead a session runs at is its own model (the
/// chunk length is fixed when a model loads) with its own tick thread, made the first time a
/// session asks for it; the default one is made at start.
pub struct StreamingEngine<B: StreamingBackend> {
    make: BackendFactory<B>,
    lookaheads: Lookaheads,
    lanes: Mutex<BTreeMap<u32, Arc<Lane<B>>>>,
    languages: StreamingLanguages,
    speech: SpeechFactory,
    observe: Option<TickTimesObserver>,
}

impl<B: StreamingBackend> std::fmt::Debug for StreamingEngine<B> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("StreamingEngine")
            .field("lookaheads", &self.lookaheads)
            .field("languages", &self.languages)
            .finish_non_exhaustive()
    }
}

impl<B: StreamingBackend> StreamingEngine<B> {
    /// Starts the engine with the model of the default lookahead, made by `make`; each other
    /// offered lookahead is made the first time a session asks for it.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the default is not offered, its model cannot be made or its
    /// thread cannot start.
    pub fn start(
        make: BackendFactory<B>,
        lookaheads: Lookaheads,
        languages: StreamingLanguages,
        speech: SpeechFactory,
        observe: Option<TickTimesObserver>,
    ) -> Result<Self, LiveError> {
        let engine = Self {
            make,
            lookaheads,
            lanes: Mutex::new(BTreeMap::new()),
            languages,
            speech,
            observe,
        };
        engine.lane(None)?;
        Ok(engine)
    }

    /// The lane of `lookahead` (the default for `None`), made now if no session asked for it
    /// before.
    fn lane(&self, lookahead: Option<u32>) -> Result<Arc<Lane<B>>, LiveError> {
        let lookahead = lookahead.unwrap_or(self.lookaheads.default);
        if !self.lookaheads.offered.contains(&lookahead) {
            return Err(LiveError::Failed(format!(
                "a lookahead of {lookahead} encoder frames is not offered (one of {:?})",
                self.lookaheads.offered
            )));
        }
        let mut lanes = lock(&self.lanes);
        if let Some(lane) = lanes.get(&lookahead) {
            return Ok(Arc::clone(lane));
        }
        let lane = Arc::new(Lane::start((self.make)(lookahead)?, self.observe.clone())?);
        lanes.insert(lookahead, Arc::clone(&lane));
        Ok(lane)
    }

    /// `process` calls so far, over every lookahead: one per tick that had audio.
    #[must_use]
    pub fn process_calls(&self) -> u64 {
        lock(&self.lanes)
            .values()
            .map(|l| l.engine.calls.load(Ordering::Relaxed))
            .sum()
    }
}

impl<B: StreamingBackend> LiveAsr for StreamingEngine<B> {
    fn kind(&self) -> LiveEngineKind {
        LiveEngineKind::NvidiaStreaming
    }

    /// The default lookahead's.
    fn info(&self) -> AsrInfo {
        let lanes = lock(&self.lanes);
        lanes.get(&self.lookaheads.default).map_or_else(
            || AsrInfo {
                model: String::new(),
                tick_ms: 0,
                commit_policy: CommitPolicy::Streaming,
                latency_class: LatencyClass::Low,
            },
            |l| l.info(),
        )
    }

    fn session_info(&self, cfg: &AsrSessionCfg) -> AsrInfo {
        self.lane(cfg.lookahead)
            .map_or_else(|_| self.info(), |l| l.info())
    }

    fn serves(&self, language: &str) -> bool {
        self.languages.covers(language)
    }

    fn offers_lookahead(&self, lookahead: u32) -> bool {
        self.lookaheads.offered.contains(&lookahead)
    }

    fn open(
        &self,
        cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        if cfg.captions == Captions::AfterSession {
            return Ok(Box::new(Silent));
        }
        let prompt = self.languages.prompt(&cfg.language)?;
        let lane = self.lane(cfg.lookahead)?;
        let hold = lane.engine.backend.hold()?;
        let speech = (self.speech)()?;
        let shared = Arc::new(SessionShared {
            uuid: cfg.session_uuid.clone(),
            sink: cfg.sink.clone(),
            mailbox: Mutex::new(VecDeque::new()),
            closed: AtomicBool::new(false),
            flushed: AtomicBool::new(false),
            flush_done: Notify::new(),
        });
        lock(&lane.engine.inbox).new.push(Slot {
            shared: Arc::clone(&shared),
            hold,
            prompt,
            stream: None,
            words: StreamWords::with_offset_ms(self.lookaheads.timing_offset_ms(cfg.lookahead)),
            origin: None,
            end: 0,
            backlog: VecDeque::new(),
            ending: Ending::Open,
            stopped: false,
        });
        Ok(Box::new(Session {
            shared,
            speech,
            ring: Arc::clone(&cfg.ring),
            cursor: cfg.ring.end(),
            stopping: false,
        }))
    }
}

/// A session that shows no captions: nothing is transcribed live.
struct Silent;

impl AsrSession for Silent {
    fn on_audio(&mut self, _ring: &PcmRing, _now: SessionTime) {}
    fn on_stop(&mut self) {}
}

struct Session {
    shared: Arc<SessionShared>,
    speech: Box<dyn SpeechSource>,
    ring: Arc<PcmRing>,
    /// First ring sample not yet handed to the stream.
    cursor: u64,
    stopping: bool,
}

impl Session {
    /// Reads the ring from the cursor to `now` into pieces, a cut at `cut_at` if one is given.
    fn read(&mut self, ring: &PcmRing, now: u64, cut_at: Option<u64>) -> Vec<Piece> {
        let want = usize::try_from(now.saturating_sub(self.cursor)).unwrap_or(usize::MAX);
        let read = ring.read_from(self.cursor, want);
        let mut pieces = Vec::new();
        if read.skipped.is_some() {
            pieces.push(Piece::Cut);
        }
        let start = read.start;
        let samples: Vec<f32> = read
            .samples
            .iter()
            .map(|s| f32::from(*s) / 32_768.0)
            .collect();
        self.cursor = start + samples.len() as u64;
        // The endpointer reports a speech end after its silence rule, so the end is usually behind
        // the cursor: the stream then ends before this read.
        let split = cut_at.map(|at| {
            usize::try_from(at.saturating_sub(start))
                .unwrap_or(usize::MAX)
                .min(samples.len())
        });
        match split {
            Some(at) => {
                let (head, tail) = samples.split_at(at);
                if !head.is_empty() {
                    pieces.push(Piece::Audio {
                        start,
                        samples: head.to_vec(),
                    });
                }
                pieces.push(Piece::Cut);
                if !tail.is_empty() {
                    pieces.push(Piece::Audio {
                        start: start + at as u64,
                        samples: tail.to_vec(),
                    });
                }
            }
            None if !samples.is_empty() => pieces.push(Piece::Audio { start, samples }),
            None => {}
        }
        pieces
    }

    fn post(&self, pieces: Vec<Piece>) {
        if !pieces.is_empty() {
            lock(&self.shared.mailbox).extend(pieces);
        }
    }
}

impl AsrSession for Session {
    fn on_audio(&mut self, ring: &PcmRing, now: SessionTime) {
        let poll = self.speech.poll(ring, now);
        // A rule-3 cut (an end and a start at one sample) keeps the stream.
        let cut = poll
            .ended_at
            .filter(|end| poll.started_at != Some(*end))
            .map(|end| end.0);
        let pieces = self.read(ring, now.0, cut);
        self.post(pieces);
    }

    fn on_stop(&mut self) {
        let ring = Arc::clone(&self.ring);
        let mut pieces = self.read(&ring, ring.end(), None);
        pieces.push(Piece::Stop);
        self.post(pieces);
        self.stopping = true;
    }

    fn stopped(&mut self) -> StopFlush {
        let shared = Arc::clone(&self.shared);
        Box::pin(async move {
            while !shared.flushed.load(Ordering::Acquire) {
                shared.flush_done.notified().await;
            }
        })
    }
}

impl Drop for Session {
    /// A session dropped without a stop (an error, the idle sweep) loses its stream at the next
    /// tick; a stopped one is flushed first and then removed by the tick.
    fn drop(&mut self) {
        if !self.stopping {
            self.shared.closed.store(true, Ordering::Release);
        }
    }
}
