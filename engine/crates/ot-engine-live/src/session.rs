//! One live session: `AwaitStart → Running → Stopping → Ended`.
//!
//! The session task reads the socket and never waits for the GPU: an audio frame is written to
//! the ring and the archive, and the parts are told new audio is there (they work on their own
//! threads). Events leave through the [`EventSink`] and a separate writer task, so a client that
//! stops reading cannot stall the reader. Timers: `start` within 5 s (4408), Ping every 10 s
//! with two misses ending `client_lost`, `Heartbeat` to Python every 10 s, `Checkpoint` every
//! 30 s with the finished segments (`segments` module docs), `max_s`
//! (`max_duration`), no audio for `live.max_session_idle_ms` (`idle`), unsent `final`s for
//! 10 s (4408, `client_lost`), revocation (4004) and engine shutdown. Every centroid tick the
//! diarizer publishes is handed to the voiceprint matcher as it arrives.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/macro.select.html> (every branch below is
//! cancellation safe: `StreamExt::next`, `Interval::tick`, `Sleep`, `WaitForCancellationFuture`,
//! a `JoinHandle`, `watch::Receiver::changed`), <https://docs.rs/tokio/1.54.1/tokio/time/enum.MissedTickBehavior.html>.

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::extract::ws::{Message, WebSocket};
use futures_util::StreamExt;
use futures_util::stream::SplitStream;
use ot_engine_core::metrics::{PhaseLabels, StartPhase};
use tokio::sync::{mpsc, watch};
use tokio::task::JoinHandle;
use tokio::time::{MissedTickBehavior, interval};
use tokio_util::sync::CancellationToken;

use crate::asr::{self, AsrSession, AsrSessionCfg};
use crate::auth::LiveClaims;
use crate::clock::{ClockEstimator, SessionTime};
use crate::control::{
    CHECKPOINT_RETRY, Checkpoint, ControlError, RetryPolicy, SessionEnd, with_retry,
};
use crate::latency::LatencyProbe;
use crate::parts::{
    ArchiveCfg, ArchiveOutcome, ArchiveSession, CentroidFeed, CentroidTick, DiarSession,
    DiarSessionCfg, IdSession, IdSessionCfg,
};
use crate::protocol::{
    AudioFormat, AudioHeader, BusyReason, ClientMsg, CloseCode, CommitPolicy, DegradedWhat,
    EndReason, LatencyClass, Limits, LiveEngineKind, SAMPLE_RATE, STREAMING_LOOKAHEADS,
    ServerEvent, VERSION, VoiceprintState,
};
use crate::ring::PcmRing;
use crate::segments::FinalSegment;
use crate::service::LiveService;
use crate::sink::EventSink;
use crate::slots::SlotLease;
use crate::ws::{CONTROL_CAPACITY, Control, MAX_FRAME_MS, await_peer_close, unix_now_us, writer};

/// Longest `stopping` waits for the ASR's last `final`s before `ended` goes out without them (a
/// decode in flight, then the utterance's last window).
const STOP_FLUSH_LIMIT: Duration = Duration::from_secs(5);

/// Audio the client may keep unsent, ms (`WebSocket.bufferedAmount` ≤ 64 000 bytes).
const SEND_BUFFER_MS: u32 = 2_000;

/// How a session ended, and the close it gets.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Ending {
    reason: EndReason,
    close: CloseCode,
    note: &'static str,
    /// The writer is stuck on a client that stopped reading: drop the socket, send nothing.
    abandon: bool,
}

impl Ending {
    const fn new(reason: EndReason, close: CloseCode, note: &'static str) -> Self {
        Self {
            reason,
            close,
            note,
            abandon: false,
        }
    }
    const fn stalled() -> Self {
        Self {
            abandon: true,
            ..Self::new(
                EndReason::ClientLost,
                CloseCode::Timeout,
                "client stopped reading",
            )
        }
    }
    const fn normal(reason: EndReason) -> Self {
        Self::new(reason, CloseCode::Normal, "ended")
    }
}

/// The parts one session opened.
struct Open {
    asr: Option<Box<dyn AsrSession>>,
    diar: Option<Box<dyn DiarSession>>,
    ident: Option<Box<dyn IdSession>>,
    /// The diarizer's centroid ticks, forwarded to `ident`.
    centroids: Option<watch::Receiver<CentroidTick>>,
    archive: Option<Box<dyn ArchiveSession>>,
    lease: SlotLease<LiveEngineKind>,
    /// The VRAM cap's permit, returned with the slot when the session ends.
    _permit: Option<Box<dyn Send + Sync>>,
    ring: Arc<PcmRing>,
    /// The ASR model serving the session; empty with none.
    model: String,
}

/// What `SessionEnded` is built from once the archive has settled.
struct EndReport {
    reason: EndReason,
    duration_s: f64,
    tail: Vec<FinalSegment>,
    model: String,
    archive: Option<Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>>>,
}

/// The ASR provider recorded on a session's draft.
const ASR_PROVIDER: &str = "ot-engine/live";
/// `SessionEnded` is retried for about a minute; the API's sweeper covers a miss.
const END_RETRY: RetryPolicy = RetryPolicy {
    timeout: Duration::from_secs(10),
    attempts: 6,
    backoff: Duration::from_millis(500),
};

/// Runs a session on an upgraded socket whose token was verified and burnt.
pub(crate) async fn run(
    socket: WebSocket,
    svc: Arc<LiveService>,
    claims: LiveClaims,
    token: String,
) {
    let (tx, mut rx) = socket.split();
    let sink = EventSink::new();
    let (ctl_tx, ctl_rx) = mpsc::channel(CONTROL_CAPACITY);
    let stop_writer = CancellationToken::new();
    let writer = tokio::spawn(writer(tx, sink.clone(), ctl_rx, stop_writer.clone()));
    let registration = svc.revocations.register(&claims.sid, &claims.sub);

    let start = tokio::select! {
        () = registration.cancelled() => Err(Ending::new(EndReason::Revoked, CloseCode::Revoked, "revoked")),
        s = await_start(&mut rx, svc.settings.start_timeout) => s,
    };
    let mut report = None;
    let ending = match start {
        Ok(start) => match open_session(&svc, &claims, &token, &start, &sink).await {
            Ok(open) => {
                let mut running = Running::new(&svc, &claims, &token, sink.clone(), open);
                let ending = running.run(&mut rx, &ctl_tx, &registration).await;
                report = Some(running.finish(ending).await);
                ending
            }
            Err(ending) => {
                report = refused_report(&ending);
                ending
            }
        },
        Err(ending) => ending,
    };
    sink.close();
    if let Some(report) = report {
        svc.tasks
            .spawn(report_end(Arc::clone(&svc), token.clone(), report));
    }
    if ending.abandon {
        stop_writer.cancel();
    } else if ctl_tx
        .send(Control::Close(ending.close, ending.note))
        .await
        .is_err()
    {
        tracing::debug!("live writer already stopped");
    }
    drop(ctl_tx);
    match tokio::time::timeout(svc.settings.stall_limit, writer).await {
        Ok(Ok(())) if !ending.abandon => {
            await_peer_close(&mut rx, svc.settings.close_grace).await;
        }
        Ok(Ok(())) => {}
        Ok(Err(e)) => tracing::warn!(error = %e, "live writer task failed"),
        Err(_) => stop_writer.cancel(),
    }
    svc.publish_slots();
    tracing::info!(sid = %claims.sid, reason = ending.reason.as_str(), "live session ended");
}

/// What the API is told about a session the engine refused after its `start` (a language it
/// cannot serve, no free slot): it recorded nothing, and the API discards its row at once instead of
/// holding the user's session cap until its sweep. A revoked session is not reported: the API
/// is the one that revoked it.
fn refused_report(ending: &Ending) -> Option<EndReport> {
    (ending.reason != EndReason::Revoked).then(|| EndReport {
        reason: ending.reason,
        duration_s: 0.0,
        tail: Vec::new(),
        model: String::new(),
        archive: None,
    })
}

/// The validated `start` message.
#[derive(Debug, Clone)]
struct Start {
    language: String,
    engine: Option<LiveEngineKind>,
    lookahead_ms: u32,
    lookahead: Option<u32>,
}

async fn await_start(rx: &mut SplitStream<WebSocket>, within: Duration) -> Result<Start, Ending> {
    let timeout = Ending::new(
        EndReason::ClientLost,
        CloseCode::Timeout,
        "no start in time",
    );
    let protocol = Ending::new(EndReason::ClientLost, CloseCode::Protocol, "start expected");
    let deadline = tokio::time::sleep(within);
    tokio::pin!(deadline);
    loop {
        let msg = tokio::select! {
            () = &mut deadline => return Err(timeout),
            m = rx.next() => m,
        };
        match msg {
            Some(Ok(Message::Text(t))) => return parse_start(t.as_str()).ok_or(protocol),
            Some(Ok(Message::Ping(_) | Message::Pong(_))) => {}
            Some(Ok(_)) => return Err(protocol),
            Some(Err(_)) | None => return Err(Ending::normal(EndReason::ClientLost)),
        }
    }
}

fn parse_start(text: &str) -> Option<Start> {
    let Ok(ClientMsg::Start {
        v,
        language,
        engine,
        lookahead_ms,
        lookahead,
        sample_rate,
        format: AudioFormat::PcmS16le,
        frame_ms,
    }) = serde_json::from_str::<ClientMsg>(text)
    else {
        return None;
    };
    let ok = v == VERSION
        && sample_rate == SAMPLE_RATE
        && (20..=MAX_FRAME_MS).contains(&frame_ms)
        && lookahead.is_none_or(|l| STREAMING_LOOKAHEADS.contains(&l));
    ok.then(|| Start {
        language,
        engine: engine.kind(),
        lookahead_ms,
        lookahead,
    })
}

/// The `ready` event: what the session runs on and how it was resolved.
fn ready_event(
    claims: &LiveClaims,
    engine: Option<LiveEngineKind>,
    why: &str,
    info: Option<&asr::AsrInfo>,
    voiceprints: bool,
) -> ServerEvent {
    ServerEvent::Ready {
        session_uuid: claims.sid.clone(),
        engine,
        engine_reason: why.to_owned(),
        model: info.map_or_else(String::new, |i| i.model.clone()),
        tick_ms: info.map_or(0, |i| i.tick_ms),
        commit_policy: info.map_or(CommitPolicy::None, |i| i.commit_policy),
        latency_class: info.map_or(LatencyClass::High, |i| i.latency_class),
        voiceprints: if voiceprints {
            VoiceprintState::Loading
        } else {
            VoiceprintState::Off
        },
        identity_display: claims.idp,
        captions: claims.txt,
        limits: Limits {
            max_s: claims.max_s,
            max_frame_ms: MAX_FRAME_MS,
            send_buffer_ms: SEND_BUFFER_MS,
        },
    }
}

/// The engine the session runs on: the one asked for, or the `auto` table's pick.
fn resolve_engine(
    svc: &LiveService,
    claims: &LiveClaims,
    start: &Start,
) -> Result<(LiveEngineKind, &'static str), asr::ResolveError> {
    let serves = |k: LiveEngineKind| {
        svc.parts
            .asr
            .iter()
            .any(|a| a.kind() == k && a.serves(&start.language))
    };
    let has_slot = |k: LiveEngineKind| svc.slots.free(k) > 0;
    match asr::resolve(
        start.engine,
        &start.language,
        &claims.engs,
        serves,
        has_slot,
    ) {
        // No engine serves the language: the session still runs, diarization only, on a slot
        // of the first engine kind the token allows.
        Err(asr::ResolveError::NoEngine) => claims
            .engs
            .iter()
            .copied()
            .find(|k| has_slot(*k))
            .map(|k| (k, "no_engine_for_language"))
            .ok_or(asr::ResolveError::NoSlot),
        resolved => resolved,
    }
}

/// An engine asked for that cannot serve the language is refused, never swapped for another.
fn refuse_engine_language(sink: &EventSink) -> Ending {
    sink.emit(
        ServerEvent::Error {
            code: "engine_language".to_owned(),
            message: "the engine asked for cannot serve the session language".to_owned(),
            fatal: true,
        },
        SessionTime::default(),
    );
    Ending::new(
        EndReason::ClientLost,
        CloseCode::Protocol,
        "engine cannot serve the language",
    )
}

/// Refuses a `start.lookahead` the resolved engine's model does not run at, before a slot is
/// taken.
fn check_lookahead(
    svc: &LiveService,
    kind: LiveEngineKind,
    start: &Start,
    sink: &EventSink,
) -> Result<(), Ending> {
    let engine = svc.parts.asr.iter().find(|a| a.kind() == kind);
    match (engine, start.lookahead) {
        (Some(e), Some(lookahead)) if !e.offers_lookahead(lookahead) => Err(refuse_lookahead(sink)),
        _ => Ok(()),
    }
}

fn refuse_lookahead(sink: &EventSink) -> Ending {
    sink.emit(
        ServerEvent::Error {
            code: "lookahead".to_owned(),
            message: "the engine's model does not run at the lookahead asked for".to_owned(),
            fatal: true,
        },
        SessionTime::default(),
    );
    Ending::new(
        EndReason::ClientLost,
        CloseCode::Protocol,
        "lookahead not offered",
    )
}

/// Resolves the engine, reserves its slot, opens the parts and sends `ready`.
/// The session's ring, with the sink measuring its events against the ring's arrival stamps.
fn measured_ring(svc: &LiveService, sink: &EventSink, kind: LiveEngineKind) -> Arc<PcmRing> {
    let ring = Arc::new(PcmRing::new(svc.settings.ring_samples));
    sink.measure(LatencyProbe::new(
        Arc::clone(&ring),
        &svc.metrics.live,
        Some(crate::service::engine_label(kind)),
    ));
    ring
}

async fn open_session(
    svc: &LiveService,
    claims: &LiveClaims,
    token: &str,
    start: &Start,
    sink: &EventSink,
) -> Result<Open, Ending> {
    let began = Instant::now();
    let busy = |reason: BusyReason| {
        svc.count_busy(reason);
        sink.emit(
            ServerEvent::Busy {
                retry_after_ms: 5_000,
                reason,
            },
            SessionTime::default(),
        );
        Ending::new(EndReason::ClientLost, CloseCode::Busy, "busy")
    };
    let (kind, why) = match resolve_engine(svc, claims, start) {
        Ok(found) => found,
        Err(asr::ResolveError::EngineLanguage) => return Err(refuse_engine_language(sink)),
        Err(_) => return Err(busy(BusyReason::LiveSlots)),
    };
    check_lookahead(svc, kind, start, sink)?;
    let lease = svc
        .slots
        .reserve(kind, &claims.sid, Instant::now())
        .map_err(|_| busy(BusyReason::LiveSlots))?;
    svc.publish_slots();
    let permit = match &svc.admission {
        Some(a) => Some(a.admit().await.map_err(&busy)?),
        None => None,
    };
    let ring = measured_ring(svc, sink, kind);
    let cfg = AsrSessionCfg {
        session_uuid: claims.sid.clone(),
        language: start.language.clone(),
        lookahead_ms: start.lookahead_ms,
        lookahead: start.lookahead,
        captions: claims.txt,
        sink: sink.clone(),
        ring: Arc::clone(&ring),
    };
    let engine = svc.parts.asr.iter().find(|a| a.kind() == kind);
    let info = engine.map(|e| e.session_info(&cfg));
    let asr = match engine.map(|e| e.open(&cfg, &lease)).transpose() {
        Ok(a) => a,
        Err(crate::error::LiveError::Busy(r)) => return Err(busy(r)),
        Err(crate::error::LiveError::Failed(m)) => {
            tracing::warn!(error = %m, "live ASR failed to open; diarization only");
            None
        }
    };
    let (feed, centroids) = CentroidFeed::channel();
    let diar = svc.parts.diar.as_ref().map(|d| {
        d.open(&DiarSessionCfg {
            session_uuid: claims.sid.clone(),
            sink: sink.clone(),
            ring: Arc::clone(&ring),
            centroids: feed,
        })
    });
    let ident = open_ident(svc, claims, token, sink);
    // Only a session with both a diarizer and a matcher has ticks to forward.
    let centroids = (diar.is_some() && ident.is_some()).then_some(centroids);
    let archive = open_archive(svc, claims, token, sink);
    let ready = ready_event(
        claims,
        asr.as_ref().map(|_| kind),
        why,
        info.as_ref(),
        ident.is_some(),
    );
    sink.emit(ready, SessionTime::default());
    if asr.is_none() {
        sink.emit(
            ServerEvent::Degraded {
                what: DegradedWhat::NoEngineForLanguage,
                from: None,
                to: None,
            },
            SessionTime::default(),
        );
    }
    svc.metrics
        .live
        .session_start_seconds
        .get_or_create(&PhaseLabels {
            phase: StartPhase::Slot,
        })
        .observe(began.elapsed().as_secs_f64());
    Ok(Open {
        asr,
        diar,
        ident,
        centroids,
        archive,
        lease,
        _permit: permit,
        ring,
        model: info.as_ref().map_or_else(String::new, |i| i.model.clone()),
    })
}

fn open_ident(
    svc: &LiveService,
    claims: &LiveClaims,
    token: &str,
    sink: &EventSink,
) -> Option<Box<dyn IdSession>> {
    let matcher = svc.parts.ident.as_ref().filter(|_| claims.vp)?;
    let cfg = IdSessionCfg {
        session_token: token.to_owned(),
        owner: claims.fk.clone(),
        identity_display: claims.idp,
        sink: sink.clone(),
    };
    matcher
        .open(&cfg)
        .inspect_err(|e| tracing::warn!(error = %e, "voiceprint matcher unavailable"))
        .ok()
}

fn open_archive(
    svc: &LiveService,
    claims: &LiveClaims,
    token: &str,
    sink: &EventSink,
) -> Option<Box<dyn ArchiveSession>> {
    let cfg = ArchiveCfg {
        session_uuid: claims.sid.clone(),
        file_uuid: claims.fid.clone(),
        session_token: token.to_owned(),
        sink: sink.clone(),
    };
    svc.parts
        .archive
        .as_ref()?
        .open(&cfg)
        .inspect_err(|e| tracing::warn!(error = %e, "live archive unavailable; the browser backup is the copy"))
        .ok()
}

/// The `Running` state.
struct Running<'a> {
    svc: &'a LiveService,
    claims: &'a LiveClaims,
    token: &'a str,
    sink: EventSink,
    open: Open,
    clock: ClockEstimator,
    started: Instant,
    last_audio: Instant,
    pings_unanswered: u32,
    heartbeat: Option<JoinHandle<Result<(), ControlError>>>,
    /// The `Checkpoint` call in flight.
    checkpoint: Option<JoinHandle<Result<(), ControlError>>>,
    /// The checkpoint not yet stored; sent again, same `seq`, until it is.
    unstored: Option<Arc<Checkpoint>>,
    /// The `seq` of the next new checkpoint.
    next_seq: u64,
}

impl<'a> Running<'a> {
    fn new(
        svc: &'a LiveService,
        claims: &'a LiveClaims,
        token: &'a str,
        sink: EventSink,
        open: Open,
    ) -> Self {
        let now = Instant::now();
        Self {
            svc,
            claims,
            token,
            sink,
            open,
            clock: ClockEstimator::default(),
            started: now,
            last_audio: now,
            pings_unanswered: 0,
            heartbeat: None,
            checkpoint: None,
            unstored: None,
            next_seq: 1,
        }
    }

    fn now(&self) -> SessionTime {
        SessionTime::from_sample(self.open.ring.end())
    }

    async fn run(
        &mut self,
        rx: &mut SplitStream<WebSocket>,
        ctl: &mpsc::Sender<Control>,
        registration: &crate::revoke::Registration,
    ) -> Ending {
        let s = &self.svc.settings;
        let mut ping = interval(s.ping_every);
        let mut beat = interval(s.heartbeat_every);
        let mut check = interval(s.check_every);
        let mut save = interval(s.checkpoint_every);
        for i in [&mut ping, &mut beat, &mut check, &mut save] {
            i.set_missed_tick_behavior(MissedTickBehavior::Delay);
            i.reset();
        }
        let max = tokio::time::sleep(Duration::from_secs(u64::from(self.claims.max_s)));
        tokio::pin!(max);
        loop {
            let step = tokio::select! {
                m = rx.next() => self.on_message(m),
                _ = ping.tick() => self.on_ping(ctl),
                _ = beat.tick() => { self.start_heartbeat(); None }
                r = poll_call(&mut self.heartbeat) => on_control("heartbeat", r),
                _ = save.tick() => { self.start_checkpoint(); None }
                r = poll_call(&mut self.checkpoint) => self.on_checkpoint(r),
                t = next_centroids(&mut self.open.centroids) => { self.on_centroids(&t); None }
                _ = check.tick() => self.on_check(),
                () = &mut max => Some(Ending::normal(EndReason::MaxDuration)),
                () = registration.cancelled() => Some(Ending::new(EndReason::Revoked, CloseCode::Revoked, "revoked")),
                () = self.svc.shutdown.cancelled() => Some(Ending::normal(EndReason::EngineShutdown)),
            };
            if let Some(ending) = step {
                return ending;
            }
        }
    }

    fn on_message(&mut self, msg: Option<Result<Message, axum::Error>>) -> Option<Ending> {
        let protocol = |note| {
            Some(Ending::new(
                EndReason::ClientLost,
                CloseCode::Protocol,
                note,
            ))
        };
        match msg {
            Some(Ok(Message::Binary(b))) => self.on_audio(&b),
            Some(Ok(Message::Text(t))) => match serde_json::from_str::<ClientMsg>(t.as_str()) {
                Ok(ClientMsg::Stop {}) => Some(Ending::normal(EndReason::ClientStop)),
                Ok(ClientMsg::Clock { t0_us }) => {
                    let t1_us = unix_now_us();
                    self.clock.observe_probe(t0_us, t1_us);
                    let reply = ServerEvent::Clock {
                        t0_us,
                        t1_us,
                        t2_us: unix_now_us(),
                    };
                    self.sink.emit(reply, self.now());
                    None
                }
                Ok(ClientMsg::Pin {
                    speaker,
                    profile_uuid,
                }) => {
                    if let Some(d) = self.open.diar.as_mut() {
                        d.on_pin(speaker, profile_uuid.is_some());
                    }
                    if let Some(id) = self.open.ident.as_mut() {
                        id.on_pin(speaker, profile_uuid.as_deref());
                    }
                    None
                }
                Ok(ClientMsg::Start { .. }) => protocol("start sent twice"),
                Err(_) => protocol("unknown message"),
            },
            Some(Ok(Message::Pong(p))) => {
                self.pings_unanswered = 0;
                let sent = <[u8; 8]>::try_from(p.as_ref()).map(u64::from_le_bytes).ok();
                if let Some(rtt) = sent.map(|s| unix_now_us().saturating_sub(s)) {
                    self.clock.observe_rtt(rtt);
                }
                None
            }
            Some(Ok(Message::Ping(_))) => None,
            Some(Ok(Message::Close(_)) | Err(_)) | None => {
                Some(Ending::normal(EndReason::ClientLost))
            }
        }
    }

    fn on_audio(&mut self, frame: &[u8]) -> Option<Ending> {
        let (header, payload) = match AudioHeader::parse(frame) {
            Ok(v) => v,
            Err(e) => {
                return Some(Ending::new(
                    EndReason::ClientLost,
                    e.close_code(),
                    "bad audio frame",
                ));
            }
        };
        let arrival = Instant::now();
        let arrival_us = unix_now_us();
        let samples: Vec<i16> = payload
            .chunks_exact(2)
            .map(|b| i16::from_le_bytes([b[0], b[1]]))
            .collect();
        let end = header.first_sample_index + samples.len() as u64;
        let elapsed =
            SessionTime::from_seconds(arrival.duration_since(self.started).as_secs_f64()).0;
        if end > elapsed + self.open.ring.capacity() as u64 {
            return Some(Ending::new(
                EndReason::ClientLost,
                CloseCode::TooFast,
                "audio faster than real time",
            ));
        }
        if self
            .open
            .ring
            .write(header.first_sample_index, &samples, arrival)
            .is_err()
        {
            return Some(Ending::new(
                EndReason::ClientLost,
                CloseCode::Protocol,
                "audio out of sequence",
            ));
        }
        self.last_audio = arrival;
        self.svc.slots.touch(&self.open.lease, arrival);
        if let Some(secs) = self.clock.ingress_seconds(header.send_unix_us, arrival_us) {
            self.svc.metrics.live.ingress_seconds.observe(secs);
        }
        let now = self.now();
        if let Some(a) = self.open.archive.as_mut() {
            a.on_frame(header.first_sample_index, &samples);
        }
        if let Some(a) = self.open.asr.as_mut() {
            a.on_audio(&self.open.ring, now);
        }
        if let Some(d) = self.open.diar.as_mut() {
            d.on_audio(&self.open.ring, now);
        }
        None
    }

    /// A diarization tick: its centroids go to the voiceprint matcher, which queues them and
    /// returns at once.
    fn on_centroids(&mut self, tick: &CentroidTick) {
        if let Some(id) = self.open.ident.as_mut() {
            id.on_centroids(tick.at, &tick.speakers);
        }
    }

    fn on_ping(&mut self, ctl: &mpsc::Sender<Control>) -> Option<Ending> {
        if self.pings_unanswered >= 2 {
            return Some(Ending::normal(EndReason::ClientLost));
        }
        self.pings_unanswered += 1;
        // A full control channel means the writer is stuck; the stall check ends the session.
        drop(ctl.try_send(Control::Ping(unix_now_us().to_le_bytes().to_vec())));
        None
    }

    fn start_heartbeat(&mut self) {
        if self.heartbeat.is_some() {
            return;
        }
        let control = Arc::clone(&self.svc.control);
        let token = self.token.to_owned();
        let duration = self.now().seconds();
        self.heartbeat = Some(tokio::spawn(async move {
            with_retry(RetryPolicy::default(), || {
                control.heartbeat(&token, duration)
            })
            .await
        }));
    }

    /// Sends the finished segments since the last checkpoint, or the unstored one again. Skipped
    /// while a call is in flight or when there is nothing to send.
    fn start_checkpoint(&mut self) {
        if self.checkpoint.is_some() {
            return;
        }
        if self.unstored.is_none() {
            let segments = self.sink.take_checkpoint(self.now());
            if segments.is_empty() {
                return;
            }
            self.unstored = Some(Arc::new(Checkpoint {
                seq: self.next_seq,
                duration_s: self.now().seconds(),
                segments,
            }));
            self.next_seq += 1;
        }
        let Some(checkpoint) = self.unstored.clone() else {
            return;
        };
        let control = Arc::clone(&self.svc.control);
        let token = self.token.to_owned();
        self.checkpoint = Some(tokio::spawn(async move {
            with_retry(CHECKPOINT_RETRY, || control.checkpoint(&token, &checkpoint)).await
        }));
    }

    /// A stored checkpoint is acknowledged; a refusal ends the session like a heartbeat's; an
    /// unreachable API keeps it for the next tick.
    fn on_checkpoint(&mut self, r: Result<(), ControlError>) -> Option<Ending> {
        if r.is_ok() {
            self.unstored = None;
            self.sink.ack_checkpoint();
            return None;
        }
        on_control("checkpoint", r)
    }

    fn on_check(&self) -> Option<Ending> {
        let now = Instant::now();
        let (over_since, at_limit) = self.sink.stalled();
        let stalled =
            over_since.is_some_and(|t| now.duration_since(t) >= self.svc.settings.stall_limit);
        if stalled || at_limit {
            return Some(Ending::stalled());
        }
        let idle = now.duration_since(self.last_audio) >= self.svc.settings.idle;
        (idle || !self.open.lease.is_held()).then(|| Ending::normal(EndReason::Idle))
    }

    /// `Stopping → Ended`: flush the parts, then `ended`. Returns what `SessionEnded` needs.
    ///
    /// `ended` is the session's last event: the ASR decodes the open utterance's last window on
    /// its own thread, so this waits (bounded) for that `final`, which a closed sink would drop.
    async fn finish(&mut self, ending: Ending) -> EndReport {
        // A checkpoint still in flight is dropped: its segments are not acknowledged, so the
        // tail carries them (the relabel rule in `segments`).
        for h in [self.heartbeat.take(), self.checkpoint.take()]
            .into_iter()
            .flatten()
        {
            h.abort();
        }
        let now = self.now();
        let flushed = self.open.asr.as_mut().map(|a| {
            a.on_stop();
            a.stopped()
        });
        if let Some(d) = self.open.diar.as_mut() {
            d.on_stop();
        }
        if let Some(i) = self.open.ident.as_mut() {
            i.on_stop();
        }
        if let Some(flushed) = flushed.filter(|_| ending.reason != EndReason::Revoked)
            && tokio::time::timeout(STOP_FLUSH_LIMIT, flushed)
                .await
                .is_err()
        {
            tracing::warn!("the ASR did not flush its last words in time; ending without them");
        }
        // A revoked session keeps nothing: its archive stops writing and the API removes it.
        let archive = self.open.archive.take().map(|a| match ending.reason {
            EndReason::Revoked => {
                let aborted = a.abort();
                Box::pin(async move {
                    aborted.await;
                    ArchiveOutcome::none()
                }) as Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>>
            }
            _ => a.finish(),
        });
        self.sink.emit(
            ServerEvent::Ended {
                reason: ending.reason,
                duration_s: now.seconds(),
                file_uuid: self.claims.fid.clone(),
                final_words: self.sink.final_words(),
            },
            now,
        );
        EndReport {
            reason: ending.reason,
            duration_s: now.seconds(),
            tail: self.sink.tail_segments(),
            model: std::mem::take(&mut self.open.model),
            archive,
        }
    }
}

/// Settles the archive, then tells the API the session is over.
async fn report_end(svc: Arc<LiveService>, token: String, report: EndReport) {
    let archive = match report.archive {
        Some(done) => done.await,
        None => ArchiveOutcome::none(),
    };
    let ended = SessionEnd {
        reason: report.reason,
        duration_s: report.duration_s,
        archive,
        tail: report.tail,
        asr_provider: ASR_PROVIDER.to_owned(),
        asr_model: report.model,
        engine_version: env!("CARGO_PKG_VERSION").to_owned(),
    };
    match with_retry(END_RETRY, || svc.control.session_ended(&token, &ended)).await {
        Ok(()) => tracing::debug!("live session end recorded"),
        Err(e) => {
            tracing::warn!(error = %e, "SessionEnded not delivered; the API's sweeper finalises it")
        }
    }
}

/// The diarizer's next centroid tick; pending for ever once there is none to wait for.
/// `watch::Receiver::changed` is cancel safe, so this is a safe `select!` branch.
async fn next_centroids(rx: &mut Option<watch::Receiver<CentroidTick>>) -> CentroidTick {
    if let Some(r) = rx.as_mut() {
        if r.changed().await.is_ok() {
            return r.borrow_and_update().clone();
        }
        // The diarizer is gone: nothing more will come.
        *rx = None;
    }
    std::future::pending().await
}

/// The result of a `LiveControl` call running on its own task; pending while there is none.
async fn poll_call(
    h: &mut Option<JoinHandle<Result<(), ControlError>>>,
) -> Result<(), ControlError> {
    let Some(handle) = h.as_mut() else {
        return std::future::pending().await;
    };
    let r = handle
        .await
        .unwrap_or_else(|e| Err(ControlError::Unavailable(e.to_string())));
    *h = None;
    r
}

/// A refused `LiveControl` call ends the session `revoked`; a failed one is logged and the
/// session continues.
fn on_control(call: &'static str, r: Result<(), ControlError>) -> Option<Ending> {
    match r {
        Ok(()) => None,
        Err(ControlError::Refused(why)) => {
            tracing::info!(reason = %why, "live session refused by the API");
            Some(Ending::new(
                EndReason::Revoked,
                CloseCode::Revoked,
                "revoked",
            ))
        }
        Err(e @ ControlError::Unavailable(_)) => {
            tracing::warn!(error = %e, call, "LiveControl call failed; the session continues");
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn start(extra: &str) -> String {
        format!(
            r#"{{"type":"start","v":1,"language":"en","engine":"nvidia_streaming","lookahead_ms":560,"sample_rate":16000,"format":"pcm_s16le","frame_ms":40{extra}}}"#
        )
    }

    #[test]
    fn a_start_may_ask_for_a_lookahead_the_streaming_model_was_trained_with() {
        assert_eq!(parse_start(&start("")).unwrap().lookahead, None);
        for l in STREAMING_LOOKAHEADS {
            let asked = parse_start(&start(&format!(r#","lookahead":{l}"#))).unwrap();
            assert_eq!(asked.lookahead, Some(l));
        }
        assert_eq!(
            STREAMING_LOOKAHEADS,
            [0, 1, 3, 6, 13],
            "every set's, together"
        );
        for l in [2, 4, 7, 14] {
            assert!(
                parse_start(&start(&format!(r#","lookahead":{l}"#))).is_none(),
                "{l} is refused"
            );
        }
    }
}
