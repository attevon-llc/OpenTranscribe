//! What every live session of one engine process shares, and the session timings.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::metrics::{
    BusyLabel, BusyLabels, EngineLabels, LiveEngine, SlotLabels, SlotState,
};
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

use crate::auth::{JtiStore, KeySet};
use crate::control::LiveControl;
use crate::parts::LiveParts;
use crate::protocol::{BusyReason, LiveEngineKind};
use crate::revoke::Revocations;
use crate::slots::SlotTable;

/// Session limits and timers. The defaults are the protocol's; tests shorten them.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LiveSettings {
    /// This engine's routable name; a token's `eng` must equal it.
    pub engine_name: String,
    /// `Origin` values allowed to open a socket (exact match).
    pub allowed_origins: Vec<String>,
    /// Ring capacity, samples (`live.ring_s` × 16 000).
    pub ring_samples: usize,
    /// No audio for this long ends the session `idle` (`live.max_session_idle_ms`).
    pub idle: Duration,
    /// Time allowed between the upgrade and `start`.
    pub start_timeout: Duration,
    /// WebSocket Ping period; two unanswered Pings end the session.
    pub ping_every: Duration,
    /// `LiveControl.Heartbeat` period.
    pub heartbeat_every: Duration,
    /// How long `final` and speaker events may stay unsent before close 4408.
    pub stall_limit: Duration,
    /// How long the engine keeps reading after it sent Close, waiting for the client's Close,
    /// before it drops the socket (RFC 6455 §7.1.1).
    pub close_grace: Duration,
    /// How often the session checks its timers.
    pub check_every: Duration,
    /// How often finished segments are sent to the API as a `Checkpoint` (30 s).
    pub checkpoint_every: Duration,
}

impl LiveSettings {
    /// The protocol defaults for an engine named `engine_name`.
    #[must_use]
    pub fn new(
        engine_name: &str,
        allowed_origins: Vec<String>,
        ring_s: u32,
        idle: Duration,
    ) -> Self {
        Self {
            engine_name: engine_name.to_owned(),
            allowed_origins,
            ring_samples: ring_s as usize * crate::protocol::SAMPLE_RATE as usize,
            idle,
            start_timeout: Duration::from_secs(5),
            ping_every: Duration::from_secs(10),
            heartbeat_every: Duration::from_secs(10),
            stall_limit: Duration::from_secs(10),
            close_grace: Duration::from_secs(5),
            check_every: Duration::from_millis(250),
            checkpoint_every: Duration::from_secs(30),
        }
    }
}

/// Admission of one more session beyond the sequence slots: the engine's VRAM cap. It lives in
/// `ot-engine-server` because the GPU layer must not be a dependency of this crate (the layering
/// test). The returned guard is held for the life of the session.
#[async_trait::async_trait]
pub trait SessionAdmission: Send + Sync {
    /// Admit a session, or say why `busy`. It may wait a bounded time for batch work to give
    /// memory back (`live.yield_wait_ms`); the session's slot is held meanwhile.
    ///
    /// # Errors
    ///
    /// The [`BusyReason`] the client is told.
    async fn admit(&self) -> Result<Box<dyn Send + Sync>, BusyReason>;
}

/// The live service of one engine process.
pub struct LiveService {
    /// Limits and timers.
    pub settings: LiveSettings,
    /// Public keys of the live token.
    pub keys: Arc<KeySet>,
    /// Single-use `jti` store.
    pub jti: Arc<dyn JtiStore>,
    /// The sequence slots.
    pub slots: SlotTable<LiveEngineKind>,
    /// The VRAM cap on top of the slots; `None` on a host without a card.
    pub admission: Option<Arc<dyn SessionAdmission>>,
    /// The parts sessions are built from.
    pub parts: LiveParts,
    /// Engine → Python calls.
    pub control: Arc<dyn LiveControl>,
    /// Open sessions, for revocation.
    pub revocations: Revocations,
    /// The engine's metrics (`live` families).
    pub metrics: Arc<EngineMetrics>,
    /// Cancelled when the engine drains.
    pub shutdown: CancellationToken,
    /// The server's drain tracker: open sessions and the work they leave behind (the end
    /// report) run on it, so a graceful drain waits for them instead of dropping them.
    pub tasks: TaskTracker,
}

impl std::fmt::Debug for LiveService {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LiveService")
            .field("settings", &self.settings)
            .field("parts", &self.parts)
            .finish_non_exhaustive()
    }
}

impl LiveService {
    /// Publishes the slot table to `ot_engine_live_slots` and the open count to
    /// `ot_engine_live_sessions`.
    pub fn publish_slots(&self) {
        for (kind, held, cap) in self.slots.snapshot() {
            let engine = engine_label(kind);
            let set = |state, v: u32| {
                self.metrics
                    .live
                    .slots
                    .get_or_create(&SlotLabels { engine, state })
                    .set(i64::from(v));
            };
            set(SlotState::Held, held);
            set(SlotState::Free, cap.saturating_sub(held));
            self.metrics
                .live
                .sessions
                .get_or_create(&EngineLabels { engine })
                .set(i64::from(held));
        }
    }

    /// Counts a `busy` answer.
    pub(crate) fn count_busy(&self, reason: BusyReason) {
        let reason = match reason {
            BusyReason::LiveSlots => BusyLabel::LiveSlots,
            BusyReason::Vram => BusyLabel::Vram,
            BusyReason::ModelLoading => BusyLabel::ModelLoading,
        };
        self.metrics
            .live
            .busy
            .get_or_create(&BusyLabels { reason })
            .inc();
    }
}

/// The metric label of an engine kind.
#[must_use]
pub(crate) const fn engine_label(kind: LiveEngineKind) -> LiveEngine {
    match kind {
        LiveEngineKind::NvidiaStreaming => LiveEngine::NvidiaStreaming,
        LiveEngineKind::Parakeet => LiveEngine::Parakeet,
        LiveEngineKind::Whisper => LiveEngine::Whisper,
    }
}
