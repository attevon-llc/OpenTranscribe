//! [`RedecodeEngine`]: a [`LiveAsr`] that serves sessions by re-decoding a trailing window of
//! the session ring on one model family and committing what two consecutive answers agree on
//! (LocalAgreement-2, [`super::agreement`]).
//!
//! The engine owns one OS thread, so device work never runs on a tokio worker. A session's
//! `on_audio` runs the pure per-session logic (`SessionCore`), copies the due window out of
//! the ring and queues it on the `OldestFormer`; the thread forms batches (at most one window
//! per session, oldest deadline first, no waiting for a fuller batch), decodes them through the
//! [`FamilyDecoder`] and sends the events. A window whose deadline passed before it was
//! dispatched is dropped and counted, except an utterance's last: finals are delayed, never
//! dropped.

use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use ot_engine_asr::ModelHold;
use tokio::sync::Notify;

use super::decoder::{DecodeRequest, Decoded, FamilyDecoder};
use super::oldest::OldestFormer;
use super::streaming::TickObserver;
use super::window::{Policy, RedecodeConfig, SessionCore, SpeechPoll, Step, Window};
use super::{AsrInfo, AsrSession, AsrSessionCfg, LanguageCover, LiveAsr, StopFlush};
use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::protocol::{
    Captions, CommitPolicy, DegradedWhat, LatencyClass, LiveEngineKind, ServerEvent,
};
use crate::ring::PcmRing;
use crate::sink::EventSink;
use crate::slots::SlotLease;

/// The voice activity of one session (the endpointer): which speech started or ended in
/// the audio that arrived since the last poll.
pub trait SpeechSource: Send {
    /// Looks at the ring up to `now`.
    fn poll(&mut self, ring: &PcmRing, now: SessionTime) -> SpeechPoll;
}

/// Makes one [`SpeechSource`] per session; it fails when the session's voice activity model
/// cannot be had, and the session then runs without captions.
pub type SpeechFactory = Arc<dyn Fn() -> Result<Box<dyn SpeechSource>, LiveError> + Send + Sync>;

/// Where one decoded window's time went.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WindowTimes {
    /// From queued to its batch's dispatch to the decoder.
    pub queue: Duration,
    /// From that dispatch to the batch's answers.
    pub compute: Duration,
}

/// Told every decoded window's [`WindowTimes`].
pub type WindowTimesObserver = Arc<dyn Fn(WindowTimes) + Send + Sync>;

struct Job {
    session: Arc<Shared>,
    window: Window,
    samples: Vec<i16>,
    queued: Instant,
}

/// What the worker thread and every session share.
struct Engine {
    decoder: Arc<dyn FamilyDecoder>,
    queue: Mutex<Queue>,
    wake: Condvar,
    next_session: AtomicU64,
    decoded: AtomicU64,
    dropped: AtomicU64,
    /// Told each decoded window's wait for its answer ([`RedecodeEngine::with_window_latency`]).
    window_latency: OnceLock<TickObserver>,
    /// Told each decoded window's queue and compute split ([`RedecodeEngine::with_window_times`]).
    window_times: OnceLock<WindowTimesObserver>,
}

struct Queue {
    former: OldestFormer<Job>,
    closed: bool,
}

struct Shared {
    id: u64,
    uuid: String,
    language: String,
    sink: EventSink,
    ring: Arc<PcmRing>,
    core: Mutex<SessionCore>,
    hop: Duration,
    engine: Arc<Engine>,
    /// The last partial window was skipped and the client has been told.
    skipping: AtomicBool,
    /// Answers being applied: counted from before the core is changed until their events are in
    /// the sink, because the core is idle (and a stop would end the session) the moment it has
    /// handed the events back.
    applying: AtomicUsize,
    /// Woken after every answer's events are sent; a stop waits on it for the last `final`.
    answered: Notify,
    /// The decoder's model kept on the card for the session's life ([`FamilyDecoder::hold`]),
    /// given back with the last holder.
    _model: Option<ModelHold>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Drop for Shared {
    /// The last holder (the session, or a window still queued) is gone: no more windows.
    fn drop(&mut self) {
        self.engine.decoder.end_session(&self.uuid);
    }
}

impl Shared {
    /// Sends a step's events and queues its window.
    fn run(self: &Arc<Self>, step: Step) {
        for (event, at) in step.events {
            self.sink.emit(event, at);
        }
        if let Some(window) = step.window {
            self.submit(window);
        }
    }

    fn submit(self: &Arc<Self>, window: Window) {
        let want = usize::try_from(window.end_sample - window.start_sample).unwrap_or(usize::MAX);
        let read = self.ring.read_from(window.start_sample, want);
        if read.start != window.start_sample || read.samples.len() != want {
            // The ring no longer holds the span (a consumer too far behind): no answer.
            self.engine.dropped.fetch_add(1, Ordering::Relaxed);
            self.answered(&window, None);
            return;
        }
        let endpoint = window.endpoint;
        let now = Instant::now();
        let job = Job {
            session: Arc::clone(self),
            window,
            samples: read.samples,
            queued: now,
        };
        lock(&self.engine.queue)
            .former
            .push(self.id, now + self.hop, endpoint, job);
        self.engine.wake.notify_one();
    }

    fn answered(self: &Arc<Self>, window: &Window, answer: Option<&Decoded>) {
        self.announce_skip(window, answer.is_some());
        self.applying.fetch_add(1, Ordering::SeqCst);
        let step = lock(&self.core).apply(window, answer);
        self.run(step);
        self.applying.fetch_sub(1, Ordering::SeqCst);
        // `notify_one` keeps a permit when nobody waits yet, so `drained` never misses this.
        self.answered.notify_one();
    }

    /// Resolves once the session owes no `final` and nothing of it is being decoded.
    async fn drained(&self) {
        // The core is read first: an answer that changed it was counted before it did.
        while !(lock(&self.core).is_idle() && self.applying.load(Ordering::SeqCst) == 0) {
            self.answered.notified().await;
        }
    }

    /// Tells the client once per run of skipped windows (a late deadline, a failed decode, audio
    /// the ring no longer held) that partials are missing; the next decoded window ends the run.
    /// An utterance's last window is not announced: its final still commits what was heard.
    fn announce_skip(&self, window: &Window, decoded: bool) {
        if decoded {
            self.skipping.store(false, Ordering::Relaxed);
        } else if !window.endpoint && !self.skipping.swap(true, Ordering::Relaxed) {
            self.sink.emit(
                ServerEvent::Degraded {
                    what: DegradedWhat::PartialsSkipped,
                    from: Some(SessionTime(window.start_sample).seconds()),
                    to: Some(SessionTime(window.end_sample).seconds()),
                },
                SessionTime(window.end_sample),
            );
        }
    }
}

impl Engine {
    /// The worker thread: form a batch, decode it, hand each answer back to its session.
    fn work(&self) {
        loop {
            let batch = {
                let mut q = lock(&self.queue);
                while q.former.is_empty() && !q.closed {
                    q = self.wake.wait(q).unwrap_or_else(PoisonError::into_inner);
                }
                if q.former.is_empty() {
                    return;
                }
                q.former.next_batch(Instant::now())
            };
            for (_, job) in batch.expired {
                self.dropped.fetch_add(1, Ordering::Relaxed);
                job.session.answered(&job.window, None);
            }
            self.decode(&batch.items);
        }
    }

    fn decode(&self, items: &[(u64, Job)]) {
        if items.is_empty() {
            return;
        }
        let requests: Vec<DecodeRequest<'_>> = items
            .iter()
            .map(|(_, j)| DecodeRequest {
                session_uuid: &j.session.uuid,
                language: &j.session.language,
                samples: &j.samples,
                prompt: &j.window.prompt,
                voiced_s: j.window.voiced_s,
                alignatt: j.window.alignatt.as_ref(),
            })
            .collect();
        let dispatched = Instant::now();
        let answers = self.decoder.decode(&requests);
        let compute = dispatched.elapsed();
        self.decoded
            .fetch_add(items.len() as u64, Ordering::Relaxed);
        if let Some(observe) = self.window_latency.get() {
            for (_, job) in items {
                observe(job.queued.elapsed());
            }
        }
        if let Some(observe) = self.window_times.get() {
            for (_, job) in items {
                observe(WindowTimes {
                    queue: dispatched.saturating_duration_since(job.queued),
                    compute,
                });
            }
        }
        for ((_, job), answer) in items.iter().zip(answers) {
            match answer {
                Ok(d) => job.session.answered(&job.window, Some(&d)),
                Err(e) => {
                    tracing::warn!(error = %e, session = %job.session.uuid, "live decode failed");
                    job.session.answered(&job.window, None);
                }
            }
        }
    }
}

/// A [`LiveAsr`] that re-decodes windows on `decoder`.
pub struct RedecodeEngine {
    engine: Arc<Engine>,
    cfg: RedecodeConfig,
    languages: LanguageCover,
    speech: SpeechFactory,
    worker: Mutex<Option<JoinHandle<()>>>,
}

impl std::fmt::Debug for RedecodeEngine {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RedecodeEngine")
            .field("cfg", &self.cfg)
            .field("languages", &self.languages)
            .finish_non_exhaustive()
    }
}

impl RedecodeEngine {
    /// Starts the worker thread.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the thread cannot start, or for AlignAtt on an engine that is
    /// not Whisper.
    pub fn start(
        decoder: Arc<dyn FamilyDecoder>,
        cfg: RedecodeConfig,
        languages: LanguageCover,
        speech: SpeechFactory,
    ) -> Result<Self, LiveError> {
        if matches!(cfg.policy, Policy::AlignAtt(_)) && decoder.kind() != LiveEngineKind::Whisper {
            return Err(LiveError::Failed(
                "AlignAtt reads Whisper's cross-attention: only a Whisper engine runs it".into(),
            ));
        }
        let engine = Arc::new(Engine {
            queue: Mutex::new(Queue {
                former: OldestFormer::new(decoder.max_batch()),
                closed: false,
            }),
            decoder,
            wake: Condvar::new(),
            next_session: AtomicU64::new(0),
            decoded: AtomicU64::new(0),
            dropped: AtomicU64::new(0),
            window_latency: OnceLock::new(),
            window_times: OnceLock::new(),
        });
        let thread_engine = Arc::clone(&engine);
        let worker = std::thread::Builder::new()
            .name("live-redecode".to_owned())
            .spawn(move || thread_engine.work())
            .map_err(|e| LiveError::Failed(format!("cannot start the re-decode thread: {e}")))?;
        Ok(Self {
            engine,
            cfg,
            languages,
            speech,
            worker: Mutex::new(Some(worker)),
        })
    }

    /// Reports, for every decoded window, the time from when it was queued to when its answer
    /// came back (`ot_engine_live_chunk_latency_seconds{engine}` and the live control loop's
    /// signal for this engine).
    #[must_use]
    pub fn with_window_latency(self, observe: TickObserver) -> Self {
        let _ = self.engine.window_latency.set(observe);
        self
    }

    /// Reports, for every decoded window, its wait from queued to its batch's dispatch and its
    /// batch's decode (`ot_engine_live_window_queue_seconds`, `_window_compute_seconds`): the
    /// split of [`Self::with_window_latency`]'s span into waiting and work.
    #[must_use]
    pub fn with_window_times(self, observe: WindowTimesObserver) -> Self {
        let _ = self.engine.window_times.set(observe);
        self
    }

    /// The model of this engine's family the session names: the token's `wm` for Whisper, `pm`
    /// for Parakeet.
    fn named_model<'a>(&self, cfg: &'a AsrSessionCfg) -> Option<&'a str> {
        match self.engine.decoder.kind() {
            LiveEngineKind::Whisper => cfg.whisper_model.as_deref(),
            LiveEngineKind::Parakeet => cfg.parakeet_model.as_deref(),
            LiveEngineKind::NvidiaStreaming => None,
        }
    }

    /// Windows decoded so far.
    #[must_use]
    pub fn windows_decoded(&self) -> u64 {
        self.engine.decoded.load(Ordering::Relaxed)
    }
}

impl Drop for RedecodeEngine {
    fn drop(&mut self) {
        lock(&self.engine.queue).closed = true;
        self.engine.wake.notify_all();
        if let Some(h) = lock(&self.worker).take() {
            // A panicked decoder already failed its windows; there is nothing more to report.
            let _ = h.join();
        }
    }
}

impl LiveAsr for RedecodeEngine {
    fn kind(&self) -> LiveEngineKind {
        self.engine.decoder.kind()
    }

    fn info(&self) -> AsrInfo {
        AsrInfo {
            model: self.engine.decoder.model().to_owned(),
            tick_ms: self.cfg.hop_ms,
            commit_policy: match self.cfg.policy {
                Policy::LocalAgreement => CommitPolicy::LocalAgreement2,
                Policy::AlignAtt(_) => CommitPolicy::AlignAtt,
            },
            latency_class: match self.kind() {
                LiveEngineKind::NvidiaStreaming => LatencyClass::Low,
                LiveEngineKind::Parakeet => LatencyClass::Medium,
                LiveEngineKind::Whisper => LatencyClass::High,
            },
        }
    }

    /// The model that decodes the session: for Whisper, the model the session names.
    fn session_info(&self, cfg: &AsrSessionCfg) -> AsrInfo {
        AsrInfo {
            model: self.engine.decoder.session_model(self.named_model(cfg)),
            ..self.info()
        }
    }

    fn serves(&self, language: &str) -> bool {
        self.languages.covers(language)
    }

    fn open(
        &self,
        cfg: &AsrSessionCfg,
        _lease: &SlotLease<LiveEngineKind>,
    ) -> Result<Box<dyn AsrSession>, LiveError> {
        if cfg.captions == Captions::AfterSession {
            return Ok(Box::new(Silent));
        }
        let model = self
            .engine
            .decoder
            .open_session(&cfg.session_uuid, self.named_model(cfg))?;
        let shared = Arc::new(Shared {
            id: self.engine.next_session.fetch_add(1, Ordering::Relaxed),
            uuid: cfg.session_uuid.clone(),
            language: cfg.language.clone(),
            sink: cfg.sink.clone(),
            ring: Arc::clone(&cfg.ring),
            core: Mutex::new(SessionCore::new(
                self.cfg,
                self.engine.decoder.word_separator(),
            )),
            hop: Duration::from_millis(u64::from(self.cfg.hop_ms)),
            engine: Arc::clone(&self.engine),
            skipping: AtomicBool::new(false),
            applying: AtomicUsize::new(0),
            answered: Notify::new(),
            _model: model,
        });
        Ok(Box::new(Session {
            shared,
            speech: (self.speech)()?,
        }))
    }
}

/// A session that shows no captions: nothing is decoded.
struct Silent;

impl AsrSession for Silent {
    fn on_audio(&mut self, _ring: &PcmRing, _now: SessionTime) {}
    fn on_stop(&mut self) {}
}

struct Session {
    shared: Arc<Shared>,
    speech: Box<dyn SpeechSource>,
}

impl AsrSession for Session {
    fn on_audio(&mut self, ring: &PcmRing, now: SessionTime) {
        let poll = self.speech.poll(ring, now);
        let step = lock(&self.shared.core).poll(poll, now);
        self.shared.run(step);
    }

    fn on_stop(&mut self) {
        let now = SessionTime(self.shared.ring.end());
        let step = lock(&self.shared.core).stop(now);
        self.shared.run(step);
    }

    fn stopped(&mut self) -> StopFlush {
        let shared = Arc::clone(&self.shared);
        Box::pin(async move { shared.drained().await })
    }
}
