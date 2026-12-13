//! The live-open cap.
//!
//! Capacity is a hard slot count and a refusal, as in WhisperLive's `max_clients` and
//! WhisperLiveKit's 403 when full: a new live session is either admitted or refused with a
//! reason, and an admitted one is never degraded. Two things bound the count, and neither is a
//! second accounting:
//!
//! - `live.max_streams`, the configured slot count;
//! - a workspace lease per session from the [`Governor`], the one book of what the card holds.
//!   A session the 8 GB floor cannot hold is refused by the same budget that refuses a model.
//!
//! **Live first, batch yields** ([`yielding`] module docs): admitting up to the live reserve never
//! fails for memory, and a session beyond it on a full card makes batch work give way, in order:
//! idle models are evicted, the running models' batch caps are halved, and the session waits a
//! bounded time for a batch unit to finish. Nothing running is stopped mid-kernel. Only when all
//! three fail is it refused, with what was tried.
//!
//! While at least one session is open the batch models run at their `live_open_max_batch`: the
//! count is published on a watch channel and [`drive_gates`] sets each runner's [`Gate`], which
//! the batcher reads when it forms a batch (so a batch already dispatched is never touched).
//! Priority follows from that order: live is admitted first, batch shrinks around it.
//!
//! **The live control loop (optional).** When the static cap alone does not hold live
//! latency under batch load, [`drive_control`] shrinks batches further: once a window it judges
//! the p95 of each live latency it is fed ([`Aimd`]) and sets every gate's [`LiveShare`] of
//! `live_open_max_batch`. The rule is TCP congestion avoidance's (RFC 5681 section 3.1):
//! multiplicative decrease, the share halved on a window over budget (its equation 4 halves the
//! window on a loss), floor one step; additive increase, one step back after `recover_windows`
//! healthy windows (one segment per round trip), never above the live-open cap. Windows are
//! tumbling, not sliding: a window ends at each judgement and every change clears the samples,
//! so latency measured before a change never judges the share after it (as RFC 5681 reacts to
//! one loss per window of data, not once per lost segment). The p95 of a window is an interval
//! histogram's (`hdrhistogram`, never a hand-rolled quantile), and the timer delays missed ticks
//! instead of bursting them (`tokio::time::MissedTickBehavior::Delay`), so a stalled loop never
//! judges several windows at once.
//!
//! The loop runs only when the deployment asks for it; without it every share stays whole and
//! the batch cap is the static live-open cap. Its default and its parameters wait for the
//! live-under-batch-load measurement rows (T14, T15).

mod yielding;

use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use hdrhistogram::Histogram;
use tokio::sync::watch;
use tokio::time::MissedTickBehavior;

use crate::batcher::LiveShare;
use crate::governor::{Governor, Lease, ModelId, VramError};
use crate::runner::Gate;

pub use yielding::{BatchYield, YieldStep, Yielded};

/// What the cap is sized from.
#[derive(Debug, Clone)]
pub struct LiveOpenCapConfig {
    /// `live.max_streams`: the most sessions open at once. 0 admits none.
    pub max_sessions: u32,
    /// Device bytes one session holds (its streaming state), leased from the governor.
    pub session_bytes: u64,
    /// The model the lease is booked against.
    pub model: ModelId,
    /// `live.yield_wait_ms`: how long a session beyond the live reserve waits for a batch unit
    /// to give its memory back before it is refused. 0 waits not at all.
    pub yield_wait: Duration,
}

/// Why a live session was refused. Every variant is shown to the user as is.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum LiveRefusal {
    /// The configured number of sessions is open.
    #[error("live transcription is at capacity: {open} of {max} sessions are open")]
    AtCapacity {
        /// Sessions open now.
        open: u32,
        /// The configured maximum.
        max: u32,
    },
    /// The card cannot hold another session beside what is loaded, after batch work was asked
    /// to give way.
    #[error("the GPU has no room for another live session: {error}; {yielded}")]
    NoVram {
        /// The last refusal of the session's lease.
        #[source]
        error: VramError,
        /// What batch work gave way before the refusal.
        yielded: Box<Yielded>,
    },
}

impl LiveRefusal {
    /// A stable code for the wire and the metrics label.
    pub fn code(&self) -> &'static str {
        match self {
            Self::AtCapacity { .. } => "live_at_capacity",
            Self::NoVram { .. } => "live_no_vram",
        }
    }
}

/// The live-open cap: admission and the open-session count.
pub struct LiveOpenCap {
    cfg: LiveOpenCapConfig,
    governor: Arc<dyn Governor>,
    /// What batch work on the card can give way; `None` where nothing can.
    batch: Option<Arc<dyn BatchYield>>,
    open: watch::Sender<u32>,
}

impl fmt::Debug for LiveOpenCap {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("LiveOpenCap")
            .field("cfg", &self.cfg)
            .field("open", &*self.open.borrow())
            .finish_non_exhaustive()
    }
}

impl LiveOpenCap {
    /// A cap with no session open. `batch` is what gives way to a session beyond the live
    /// reserve (the card's model registry); `None` refuses such a session as soon as its lease is.
    pub fn new(
        cfg: LiveOpenCapConfig,
        governor: Arc<dyn Governor>,
        batch: Option<Arc<dyn BatchYield>>,
    ) -> Arc<Self> {
        Arc::new(Self {
            cfg,
            governor,
            batch,
            open: watch::channel(0).0,
        })
    }

    /// Sessions open now.
    pub fn open(&self) -> u32 {
        *self.open.borrow()
    }

    /// The open-session count, as [`drive_gates`] reads it.
    pub fn subscribe(&self) -> watch::Receiver<u32> {
        self.open.subscribe()
    }

    /// Admit a session, or say why not: a slot, then the session's lease, from the live reserve
    /// or after batch work gave way ([`yielding`] module docs). The permit holds the slot and the
    /// lease; both go back when it is dropped, and so does the slot when this future is dropped
    /// before it answers.
    ///
    /// # Errors
    ///
    /// [`LiveRefusal`]: the slot count is reached, or the lease is refused after every yield step.
    pub async fn admit(self: &Arc<Self>) -> Result<LivePermit, LiveRefusal> {
        let max = self.cfg.max_sessions;
        let taken = self.open.send_if_modified(|n| {
            let free = *n < max;
            if free {
                *n += 1;
            }
            free
        });
        if !taken {
            return Err(LiveRefusal::AtCapacity {
                open: self.open(),
                max,
            });
        }
        let slot = Slot(Arc::clone(self));
        let (lease, yielded) = self.lease_or_yield().await?;
        Ok(LivePermit {
            _lease: lease,
            yielded,
            _slot: slot,
        })
    }

    fn release(&self) {
        self.open.send_modify(|n| *n = n.saturating_sub(1));
    }
}

/// A taken slot, given back when dropped.
#[derive(Debug)]
struct Slot(Arc<LiveOpenCap>);

impl Drop for Slot {
    fn drop(&mut self) {
        self.0.release();
    }
}

/// One admitted session's slot and lease.
#[derive(Debug)]
#[must_use = "dropping a permit ends the session's slot"]
pub struct LivePermit {
    _lease: Lease,
    yielded: Yielded,
    _slot: Slot,
}

impl LivePermit {
    /// What batch work gave way for this session; empty when it fit at once.
    pub fn yielded(&self) -> &Yielded {
        &self.yielded
    }
}

/// Keep every gate open exactly while a session is. Returns when the cap is dropped, with the
/// gates closed.
pub async fn drive_gates(mut open: watch::Receiver<u32>, gates: Vec<Arc<Gate>>) {
    loop {
        let any = *open.borrow_and_update() > 0;
        for g in &gates {
            g.set_live_open(any);
        }
        if open.changed().await.is_err() {
            break;
        }
    }
    for g in &gates {
        g.set_live_open(false);
    }
}

/// One live latency the control loop watches, with the p95 it must stay under.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Signal {
    /// The engine label of the latency, as in `ot_engine_live_chunk_latency_seconds{engine}`.
    pub name: String,
    /// The p95 it must stay under.
    pub budget: Duration,
}

/// The live control loop's settings (module docs).
///
/// The defaults are a 2 s window, recovery after one healthy window, and the
/// streaming chunk target of p95 at most 150 ms. They hold until the live-under-batch-load
/// rows measure them.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AimdConfig {
    /// How often the loop judges, and the span of samples one judgement reads.
    pub window: Duration,
    /// The share's resolution: the share is `level / steps` of `live_open_max_batch`, and one
    /// recovery adds one step.
    pub steps: u32,
    /// Healthy windows in a row before the share grows one step.
    pub recover_windows: u32,
    /// Samples a signal needs in a window before its p95 counts; fewer carry over.
    pub min_samples: u64,
    /// What is watched; a window over any budget shrinks the share.
    pub signals: Vec<Signal>,
}

impl Default for AimdConfig {
    fn default() -> Self {
        Self {
            window: Duration::from_secs(2),
            steps: 16,
            recover_windows: 1,
            min_samples: 10,
            signals: vec![Signal {
                name: "nvidia_streaming".to_owned(),
                budget: Duration::from_millis(150),
            }],
        }
    }
}

/// Settings the control loop cannot run with.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[non_exhaustive]
pub enum AimdConfigError {
    /// A count or a duration is zero.
    #[error("live control: {0} must be above zero")]
    Zero(&'static str),
    /// Nothing is watched.
    #[error("live control: no latency is watched")]
    NoSignals,
    /// One latency is listed twice.
    #[error("live control: the latency {0} is listed twice")]
    Duplicate(String),
    /// The latency histogram refused its range.
    #[error("live control: the latency histogram cannot be built: {0}")]
    Histogram(String),
}

/// What one judgement changed, in steps of [`AimdConfig::steps`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Adjust {
    /// A window was over budget: the share halved.
    Shrink {
        /// The level before.
        from: u32,
        /// The level after.
        to: u32,
    },
    /// Enough healthy windows: the share grew one step.
    Grow {
        /// The level before.
        from: u32,
        /// The level after.
        to: u32,
    },
}

/// What the loop has done since it started, for the scheduler's metrics.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct AimdCounts {
    /// Windows judged while a session was open.
    pub windows: u64,
    /// Times the share halved.
    pub shrinks: u64,
    /// Times the share grew a step.
    pub grows: u64,
}

/// Histogram range in microseconds: 1 us to 10 min, two significant digits.
const HIST_LOW_US: u64 = 1;
const HIST_HIGH_US: u64 = 600_000_000;
const HIST_SIGFIG: u8 = 2;

struct AimdState {
    level: u32,
    healthy: u32,
    samples: Vec<Histogram<u64>>,
    counts: AimdCounts,
}

impl AimdState {
    fn clear(&mut self) {
        self.samples.iter_mut().for_each(Histogram::reset);
    }
}

/// The additive-increase / multiplicative-decrease rule over the live latencies (module docs).
/// Pure: it judges when [`Aimd::judge`] is called, and [`drive_control`] calls it.
pub struct Aimd {
    cfg: AimdConfig,
    state: Mutex<AimdState>,
}

impl fmt::Debug for Aimd {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Aimd")
            .field("cfg", &self.cfg)
            .field("level", &self.level())
            .finish_non_exhaustive()
    }
}

impl Aimd {
    /// A loop at the whole share.
    ///
    /// # Errors
    ///
    /// [`AimdConfigError`] for settings it cannot run with.
    pub fn new(cfg: AimdConfig) -> Result<Arc<Self>, AimdConfigError> {
        let zero = [
            (cfg.window.is_zero(), "window"),
            (cfg.steps == 0, "steps"),
            (cfg.recover_windows == 0, "recover_windows"),
            (cfg.min_samples == 0, "min_samples"),
            (
                cfg.signals.iter().any(|s| s.budget.is_zero()),
                "a latency budget",
            ),
        ];
        if let Some((_, what)) = zero.iter().find(|(bad, _)| *bad) {
            return Err(AimdConfigError::Zero(what));
        }
        if cfg.signals.is_empty() {
            return Err(AimdConfigError::NoSignals);
        }
        for (i, s) in cfg.signals.iter().enumerate() {
            if cfg.signals[..i].iter().any(|t| t.name == s.name) {
                return Err(AimdConfigError::Duplicate(s.name.clone()));
            }
        }
        let samples = cfg
            .signals
            .iter()
            .map(|_| Histogram::new_with_bounds(HIST_LOW_US, HIST_HIGH_US, HIST_SIGFIG))
            .collect::<Result<Vec<_>, _>>()
            .map_err(|e| AimdConfigError::Histogram(e.to_string()))?;
        Ok(Arc::new(Self {
            state: Mutex::new(AimdState {
                level: cfg.steps,
                healthy: 0,
                samples,
                counts: AimdCounts::default(),
            }),
            cfg,
        }))
    }

    fn lock(&self) -> MutexGuard<'_, AimdState> {
        // Every update is whole under the lock, so a poisoned one still holds a consistent state.
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The window the loop judges at.
    pub fn window(&self) -> Duration {
        self.cfg.window
    }

    /// The level now, 1 to [`AimdConfig::steps`].
    pub fn level(&self) -> u32 {
        self.lock().level
    }

    /// The share of `live_open_max_batch` now.
    pub fn share(&self) -> LiveShare {
        LiveShare::of_steps(self.level(), self.cfg.steps)
    }

    /// What it has done so far.
    pub fn counts(&self) -> AimdCounts {
        self.lock().counts
    }

    /// The recorder of the latency `name`; `None` when it is not watched.
    pub fn recorder(self: &Arc<Self>, name: &str) -> Option<LatencyRecorder> {
        let index = self.cfg.signals.iter().position(|s| s.name == name)?;
        Some(LatencyRecorder {
            aimd: Arc::clone(self),
            index,
        })
    }

    fn record(&self, index: usize, latency: Duration) {
        let us = u64::try_from(latency.as_micros()).unwrap_or(u64::MAX);
        if let Some(h) = self.lock().samples.get_mut(index) {
            h.saturating_record(us.max(HIST_LOW_US));
        }
    }

    /// No session is open: the samples and the healthy run belong to sessions that ended. The
    /// level is kept.
    pub fn idle(&self) {
        let mut st = self.lock();
        st.healthy = 0;
        st.clear();
    }

    /// Judge the window that ends now (module docs). A signal with fewer than `min_samples`
    /// samples is not judged and keeps them for the next window.
    pub fn judge(&self) -> Option<Adjust> {
        let mut st = self.lock();
        st.counts.windows += 1;
        let mut judged = false;
        let mut breach = false;
        for (sig, h) in self.cfg.signals.iter().zip(&st.samples) {
            if h.len() >= self.cfg.min_samples {
                judged = true;
                let p95 = Duration::from_micros(h.value_at_quantile(0.95));
                breach |= p95 > sig.budget;
            }
        }
        if breach {
            st.healthy = 0;
            st.clear();
            let from = st.level;
            let to = (from / 2).max(1);
            if to == from {
                return None;
            }
            st.level = to;
            st.counts.shrinks += 1;
            return Some(Adjust::Shrink { from, to });
        }
        if !judged {
            return None;
        }
        let min = self.cfg.min_samples;
        st.samples
            .iter_mut()
            .filter(|h| h.len() >= min)
            .for_each(Histogram::reset);
        if st.level >= self.cfg.steps {
            st.healthy = 0;
            return None;
        }
        st.healthy += 1;
        if st.healthy < self.cfg.recover_windows {
            return None;
        }
        st.healthy = 0;
        st.clear();
        let from = st.level;
        st.level = from + 1;
        st.counts.grows += 1;
        Some(Adjust::Grow { from, to: from + 1 })
    }
}

/// Feeds one watched latency into the loop, from any thread.
#[derive(Debug, Clone)]
pub struct LatencyRecorder {
    aimd: Arc<Aimd>,
    index: usize,
}

impl LatencyRecorder {
    /// One sample (a live engine's tick, for example).
    pub fn record(&self, latency: Duration) {
        self.aimd.record(self.index, latency);
    }
}

/// Where the control loop reports what it does (the engine's metrics).
pub trait ControlSink: Send + Sync {
    /// The share every gate has now: at the start, after each change, and whole at the end.
    fn share(&self, share: LiveShare);
    /// One change the loop made.
    fn adjusted(&self, adjust: Adjust);
}

/// Run the live control loop (module docs): once a window, while a session is open, judge it and
/// set every gate's share, telling `sink`. Returns when the cap is dropped, with every share
/// whole.
pub async fn drive_control(
    aimd: Arc<Aimd>,
    mut open: watch::Receiver<u32>,
    gates: Vec<Arc<Gate>>,
    sink: Arc<dyn ControlSink>,
) {
    let set = |share: LiveShare| {
        for g in &gates {
            g.set_live_share(share);
        }
        sink.share(share);
    };
    set(aimd.share());
    let mut tick = tokio::time::interval(aimd.window());
    tick.set_missed_tick_behavior(MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            _ = tick.tick() => {
                if *open.borrow() == 0 {
                    continue;
                }
                if let Some(adjust) = aimd.judge() {
                    let share = aimd.share();
                    tracing::info!(?adjust, share_permille = share.permille(), "live control changed the batch share");
                    sink.adjusted(adjust);
                    set(share);
                }
            }
            changed = open.changed() => {
                if changed.is_err() {
                    break;
                }
                if *open.borrow_and_update() == 0 {
                    aimd.idle();
                }
            }
        }
    }
    set(LiveShare::FULL);
}
