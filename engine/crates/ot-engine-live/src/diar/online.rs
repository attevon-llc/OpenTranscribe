//! [`OnlineDiarizer`]: the [`LiveDiarizer`] every live session's speakers come from.
//!
//! One task ticks every `tick` (a [`tokio::time::Interval`] with
//! [`MissedTickBehavior::Skip`]: a tick that overruns makes the next one late, it never queues a
//! burst). Each tick:
//!
//! 1. every open session gives the windows its audio has completed (at most
//!    `max_windows_per_tick`, oldest first; a session that fell behind catches up over a few
//!    ticks, because diart's aggregation needs every window in order);
//! 2. **one** segmentation call for all of them;
//! 3. **one** masked-embedding call for every local speaker active in them (peak activation at
//!    or above `tau_active`, the clustering's own test);
//! 4. per session, in order, each window through `ot-diart`, its `turn` and `speaker` events to
//!    the session's sink, then the running centroids of every numbered speaker to the session's
//!    [`crate::parts::CentroidFeed`] for the voiceprint matcher.
//!
//! The model work runs on the engine's model runner (class `Live`, behind [`LiveDiarModels`]);
//! this task only waits for it and runs the clustering, which is a few small matrices per window.
//! A failed model call changes nothing: the same windows are tried again next tick.
//!
//! Embeddings are L2-normalised before clustering, as diart's embedding block does
//! (`OverlapAwareSpeakerEmbedding(normalize=True)`), so centroids are sums of unit vectors.
//! The number of speakers is not capped unless `cluster.max_speakers` says so.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/time/struct.Interval.html>,
//! <https://docs.rs/tokio/1.54.1/tokio/time/enum.MissedTickBehavior.html>.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use ot_diart::{ClusterConfig, DiarizerConfig, DiartError, Embeddings, OnlineDiarizer as Diart};
use ot_engine_core::metrics::EngineMetrics;
use tokio::runtime::Handle;
use tokio::time::{MissedTickBehavior, interval};
use tokio_util::sync::{CancellationToken, DropGuard};

use super::consolidate::ConsolidationSettings;
use super::models::{LiveDiarModels, LocalSegmentation, MaskRequest};
use super::stream::{DueWindow, Geometry, Stream, segmentation};
use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::parts::{CentroidFeed, DiarSession, DiarSessionCfg, LiveDiarizer};
use crate::protocol::SAMPLE_RATE;
use crate::sink::EventSink;

/// How the online diarizer runs (`[live.diar]`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct OnlineSettings {
    /// Wall time between two ticks.
    pub tick: Duration,
    /// Audio between two windows of a session, ms (diart `step`).
    pub step_ms: u32,
    /// How far behind a window's end its answered region lies, ms (diart `latency`).
    pub latency_ms: u32,
    /// diart's clustering thresholds and the optional cap on speakers.
    pub cluster: ClusterConfig,
    /// Windows one session may run in one tick when it is behind.
    pub max_windows_per_tick: usize,
    /// Periodic consolidation with `speaker_relabel`, or `None` (the default: off until the
    /// online DER and label-stability measurement asks for it).
    pub consolidation: Option<ConsolidationSettings>,
}

impl OnlineSettings {
    /// diart's 0.5 s step on a 0.5 s tick, a 1 s latency (prior-art plan C-3), diart's AMI
    /// thresholds (`tau_active` 0.507, `rho_update` 0.006, `delta_new` 1.057, plan C-6), no cap
    /// on speakers, up to four windows of catch-up per tick, and no consolidation.
    #[must_use]
    pub fn new() -> Self {
        Self {
            tick: Duration::from_millis(500),
            step_ms: 500,
            latency_ms: 1_000,
            cluster: ClusterConfig {
                tau_active: 0.507,
                rho_update: 0.006,
                delta_new: 1.057,
                max_speakers: None,
            },
            max_windows_per_tick: 4,
            consolidation: None,
        }
    }
}

impl Default for OnlineSettings {
    fn default() -> Self {
        Self::new()
    }
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// One session as the tick sees it.
struct Slot {
    /// One past the newest sample the session announced.
    heard: AtomicU64,
    state: Mutex<SlotState>,
}

struct SlotState {
    stream: Stream,
    sink: EventSink,
    feed: CentroidFeed,
    stopped: bool,
}

impl SlotState {
    /// Emits `events` at the newest window's time, then how far the turns are final (so a
    /// word is never labelled before the turns covering it are in), and publishes the
    /// centroids.
    fn publish(&self, events: Vec<crate::protocol::ServerEvent>) {
        let at = self.stream.at();
        for e in events {
            self.sink.emit(e, at);
        }
        self.sink.diarized_to(self.stream.settled());
        self.feed.publish(at, self.stream.centroids());
    }
}

/// What the tick task and every session share.
struct Engine {
    models: Arc<dyn LiveDiarModels>,
    settings: OnlineSettings,
    geometry: Geometry,
    /// A stream at its start, validated once; every session gets a copy.
    template: Diart,
    sessions: Mutex<BTreeMap<u64, Arc<Slot>>>,
    next_id: AtomicU64,
    /// Frames of one window, learnt from the first segmentation (0 until then).
    frames: AtomicUsize,
    /// The last model call failed.
    failing: AtomicBool,
    metrics: Arc<EngineMetrics>,
}

/// The windows of one session in one tick, and where they sit in the tick's batch.
struct Planned {
    slot: Arc<Slot>,
    windows: Vec<DueWindow>,
    first: usize,
}

impl Engine {
    async fn tick(&self) {
        let started = Instant::now();
        let plan = self.plan();
        if plan.is_empty() {
            return;
        }
        let windows: Vec<Arc<[f32]>> = plan
            .iter()
            .flat_map(|p| p.windows.iter().map(|w| Arc::clone(&w.audio)))
            .collect();
        let n = windows.len();
        let segs = match self.models.segment(windows.clone()).await {
            Ok(s) if s.len() == n => s,
            Ok(s) => {
                let e = LiveError::Failed(format!("{} segmentations for {n} windows", s.len()));
                return self.failed("segmentation", &e);
            }
            Err(e) => return self.failed("segmentation", &e),
        };
        if let Some(f) = segs.iter().flatten().map(|s| s.frames).next() {
            self.frames.store(f, Ordering::Relaxed);
        }
        let frames = self.frames.load(Ordering::Relaxed);
        if frames == 0 {
            return;
        }
        let Some(embeddings) = self.embed(windows, &segs).await else {
            return;
        };
        self.failing.store(false, Ordering::Relaxed);
        for p in plan {
            self.apply(&p, &segs, &embeddings, frames);
        }
        self.metrics
            .live
            .diar_tick_seconds
            .observe(started.elapsed().as_secs_f64());
    }

    /// The windows due in every open session.
    fn plan(&self) -> Vec<Planned> {
        let slots: Vec<Arc<Slot>> = lock(&self.sessions).values().cloned().collect();
        let mut first = 0;
        let mut plan = Vec::new();
        for slot in slots {
            let heard = slot.heard.load(Ordering::Acquire);
            let windows = {
                let state = lock(&slot.state);
                if state.stopped {
                    continue;
                }
                state.stream.due(heard, self.settings.max_windows_per_tick)
            };
            if windows.is_empty() {
                continue;
            }
            let count = windows.len();
            plan.push(Planned {
                slot,
                windows,
                first,
            });
            first += count;
        }
        plan
    }

    /// One normalised embedding (or a NaN row: not embedded) per local speaker of every window;
    /// `None` when the embedding call failed.
    async fn embed(
        &self,
        windows: Vec<Arc<[f32]>>,
        segs: &[Option<LocalSegmentation>],
    ) -> Option<Vec<Vec<f32>>> {
        let dim = self.models.embedding_dim();
        let tau = self.settings.cluster.tau_active as f32;
        let mut rows: Vec<Vec<f32>> = segs
            .iter()
            .map(|s| vec![f32::NAN; s.as_ref().map_or(1, |s| s.speakers) * dim])
            .collect();
        let mut owners = Vec::new();
        let mut requests = Vec::new();
        for (w, seg) in segs.iter().enumerate() {
            let Some(seg) = seg else { continue };
            for speaker in 0..seg.speakers {
                let peak = seg.column(speaker).fold(0.0_f32, f32::max);
                if peak >= tau {
                    owners.push((w, speaker));
                    requests.push(MaskRequest {
                        window: w,
                        mask: seg.column(speaker).collect(),
                        clean_mask: seg.clean_column(speaker),
                    });
                }
            }
        }
        if requests.is_empty() {
            return Some(rows);
        }
        let asked = requests.len();
        let got = match self.models.embed(windows, requests).await {
            Ok(e) if e.len() == asked => e,
            Ok(e) => {
                let e = LiveError::Failed(format!("{} embeddings for {asked} requests", e.len()));
                self.failed("embedding", &e);
                return None;
            }
            Err(e) => {
                self.failed("embedding", &e);
                return None;
            }
        };
        for ((w, speaker), v) in owners.into_iter().zip(got) {
            if let Some(unit) = v.filter(|v| v.len() == dim).and_then(normalised) {
                rows[w][speaker * dim..(speaker + 1) * dim].copy_from_slice(&unit);
            }
        }
        Some(rows)
    }

    /// Runs one session's windows of this tick and publishes what they settled.
    fn apply(
        &self,
        p: &Planned,
        segs: &[Option<LocalSegmentation>],
        rows: &[Vec<f32>],
        frames: usize,
    ) {
        let dim = self.models.embedding_dim();
        let mut state = lock(&p.slot.state);
        if state.stopped {
            return;
        }
        let mut events = Vec::new();
        for (i, window) in p.windows.iter().enumerate() {
            let w = p.first + i;
            let run = segmentation(segs[w].as_ref(), frames).and_then(|seg| {
                let emb = Embeddings::new(seg.speakers(), dim, rows[w].clone())?;
                state.stream.apply(window.k, &seg, &emb)
            });
            match run {
                Ok(e) => events.extend(e),
                Err(e) => skip(&mut state.stream, window.k, &e),
            }
        }
        state.publish(events);
    }

    /// A model call failed: nothing advances and the windows are tried again next tick. The
    /// first failure after a success is a warning; the repeats while it lasts are debug lines,
    /// so an outage does not log twice a second.
    fn failed(&self, call: &'static str, e: &LiveError) {
        if self.failing.swap(true, Ordering::Relaxed) {
            tracing::debug!(error = %e, call, "live diarization call still failing");
        } else {
            tracing::warn!(error = %e, call, "live diarization call failed; retrying each tick");
        }
    }

    fn remove(&self, id: u64) {
        lock(&self.sessions).remove(&id);
    }
}

/// A window diart refused (a model matrix of the wrong shape): it is passed over so the stream
/// does not stall on it.
fn skip(stream: &mut Stream, k: u64, e: &DiartError) {
    tracing::warn!(error = %e, window = k, "live diarization skipped a window");
    stream.pass(k);
}

/// `v / |v|`, or `None` for a vector that has no direction.
fn normalised(v: Vec<f32>) -> Option<Vec<f32>> {
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    (norm.is_finite() && norm > 0.0).then(|| v.into_iter().map(|x| x / norm).collect())
}

/// Online diarization for every live session of this engine.
pub struct OnlineDiarizer {
    engine: Arc<Engine>,
    _stop: DropGuard,
}

impl std::fmt::Debug for OnlineDiarizer {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("OnlineDiarizer")
            .field("settings", &self.engine.settings)
            .finish_non_exhaustive()
    }
}

impl OnlineDiarizer {
    /// Starts the tick task on `rt`. It stops when the diarizer is dropped.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] for settings diart refuses (a threshold out of range, a latency
    /// below the step or past the window) or a step that is not a whole number of samples
    /// below the window.
    pub fn start(
        models: Arc<dyn LiveDiarModels>,
        settings: OnlineSettings,
        metrics: Arc<EngineMetrics>,
        rt: &Handle,
    ) -> Result<Self, LiveError> {
        let step = u64::from(settings.step_ms) * u64::from(SAMPLE_RATE) / 1_000;
        let window = models.window_samples() as u64;
        if step == 0 || step > window || settings.max_windows_per_tick == 0 {
            return Err(LiveError::Failed(format!(
                "live diarization needs 0 < step <= window ({step} vs {window} samples) and at \
                 least one window per tick"
            )));
        }
        let rate = f64::from(SAMPLE_RATE);
        let template = Diart::new(DiarizerConfig {
            cluster: settings.cluster,
            step_s: step as f64 / rate,
            latency_s: f64::from(settings.latency_ms) / 1_000.0,
            window_s: window as f64 / rate,
        })
        .map_err(|e| LiveError::Failed(format!("live diarization settings: {e}")))?;
        let engine = Arc::new(Engine {
            models,
            settings,
            geometry: Geometry { window, step },
            template,
            sessions: Mutex::new(BTreeMap::new()),
            next_id: AtomicU64::new(1),
            frames: AtomicUsize::new(0),
            failing: AtomicBool::new(false),
            metrics,
        });
        let stop = CancellationToken::new();
        rt.spawn(run(Arc::clone(&engine), stop.clone()));
        Ok(Self {
            engine,
            _stop: stop.drop_guard(),
        })
    }
}

async fn run(engine: Arc<Engine>, stop: CancellationToken) {
    let mut ticks = interval(engine.settings.tick);
    ticks.set_missed_tick_behavior(MissedTickBehavior::Skip);
    loop {
        tokio::select! {
            biased;
            () = stop.cancelled() => break,
            _ = ticks.tick() => engine.tick().await,
        }
    }
}

impl LiveDiarizer for OnlineDiarizer {
    fn open(&self, cfg: &DiarSessionCfg) -> Box<dyn DiarSession> {
        let e = &self.engine;
        let id = e.next_id.fetch_add(1, Ordering::Relaxed);
        // Words wait for this session's turns from the start (`EventSink::diarized_to`).
        cfg.sink.diarized_to(0.0);
        let slot = Arc::new(Slot {
            heard: AtomicU64::new(0),
            state: Mutex::new(SlotState {
                stream: Stream::new(
                    e.geometry,
                    e.template.clone(),
                    Arc::clone(&cfg.ring),
                    e.settings.cluster.rho_update,
                    e.settings.consolidation,
                ),
                sink: cfg.sink.clone(),
                feed: cfg.centroids.clone(),
                stopped: false,
            }),
        });
        lock(&e.sessions).insert(id, Arc::clone(&slot));
        Box::new(OnlineSession {
            id,
            slot,
            engine: Arc::clone(e),
        })
    }
}

/// One session's handle; closing it (or dropping it) takes the session off the tick.
struct OnlineSession {
    id: u64,
    slot: Arc<Slot>,
    engine: Arc<Engine>,
}

impl DiarSession for OnlineSession {
    fn on_audio(&mut self, _ring: &crate::ring::PcmRing, now: SessionTime) {
        self.slot.heard.fetch_max(now.0, Ordering::AcqRel);
    }

    fn on_pin(&mut self, speaker: u32, pinned: bool) {
        lock(&self.slot.state).stream.pin(speaker, pinned);
    }

    fn on_stop(&mut self) {
        let mut state = lock(&self.slot.state);
        if !state.stopped {
            state.stopped = true;
            let events = state.stream.finish();
            state.publish(events);
            // Every turn is confirmed: the rest of the session is settled.
            state.sink.diarized_to(f64::INFINITY);
        }
        drop(state);
        self.engine.remove(self.id);
    }
}

impl Drop for OnlineSession {
    fn drop(&mut self) {
        self.engine.remove(self.id);
    }
}
