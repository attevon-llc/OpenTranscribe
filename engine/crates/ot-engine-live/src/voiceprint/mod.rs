//! Live speaker identification against the owner's voiceprints (L4-G1; plan W4 §10, prior-art
//! plan §2.6): the host index and the matcher that reads it. Open-set identification is cosine
//! scoring of an L2-normalised embedding against enrolled centroids with a threshold, as
//! sherpa-onnx's `SpeakerEmbeddingManager` does; the vectors are the ones `speakers_v5` holds,
//! so a live score and the batch matcher's agree (§3 P7).
//!
//! | Module | Concern |
//! |---|---|
//! | [`source`] | The two `LiveControl` voiceprint calls as a trait over plain types |
//! | [`index`] | The matrix, `Q · Pᵀ`, top-2; a deleted row never matches |
//! | [`device`] | The device copy of a large index: candidates the host re-scores |
//! | [`store`] | The indexes held, shared by scope, bounded, LRU; the delete log |
//! | [`sync`] | Load at session start, `voiceprint_changes`, 60 s validation |
//! | [`matcher`] | One speaker's bands, hold ticks and hysteresis (pure) |
//!
//! Suggestions only. The display policy comes from Python in the token's `idp` claim
//! (`suggestion_only` by default until T11 measures HIGH-band precision); HIGH shows a name,
//! unconfirmed, only under `name_unconfirmed`. Nothing is ever applied to a speaker without the
//! user's click.

pub mod device;
pub mod index;
pub mod matcher;
mod session;
pub mod source;
pub mod store;
pub mod sync;
mod worker;

use std::sync::Arc;
use std::sync::mpsc::{SyncSender, TrySendError};
use std::time::{Duration, Instant};

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::metrics::{PhaseLabels, StartPhase};
use tokio::runtime::Handle;
use tokio_util::sync::{CancellationToken, DropGuard};

use self::device::DevicePlacement;
use self::session::SessionCore;
use self::source::ModelPin;
use self::store::StoreLimits;
use self::sync::IndexSync;
use self::worker::Tick;
use crate::clock::SessionTime;
use crate::control::RetryPolicy;
use crate::error::LiveError;
use crate::parts::{IdSession, IdSessionCfg, IdentityMatcher, SpeakerCentroid};

/// What bounds the voiceprint matcher.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VoiceprintSettings {
    /// The embedding space of this engine; rows in another are refused.
    pub model: ModelPin,
    /// Memory and count of the indexes held.
    pub store: StoreLimits,
    /// Profiles one index may hold.
    pub max_profiles: usize,
    /// How often every index with a session is re-validated (60 s: pub/sub is at most once).
    pub revalidate: Duration,
    /// Bound and retries of a small call (`ValidateIndexVersion`, a one-profile fetch).
    pub call: RetryPolicy,
    /// Bound and retries of a whole-scope load.
    pub load: RetryPolicy,
    /// Longest wait for the next chunk of a stream.
    pub chunk_timeout: Duration,
    /// When an index keeps a device copy (`[live.voiceprint] device_index_above_profiles`);
    /// `None`, the default until the T10 measurement sets it, keeps every index on the host.
    pub device: Option<DevicePlacement>,
}

impl VoiceprintSettings {
    /// The defaults for an engine embedding with `model`.
    #[must_use]
    pub fn new(model: ModelPin) -> Self {
        Self {
            model,
            store: StoreLimits::default(),
            max_profiles: 250_000,
            revalidate: Duration::from_secs(60),
            call: RetryPolicy::default(),
            load: RetryPolicy {
                timeout: Duration::from_secs(60),
                attempts: 3,
                backoff: Duration::from_millis(500),
            },
            chunk_timeout: Duration::from_secs(10),
            device: None,
        }
    }
}

/// The voiceprint matcher of an engine: opens a [`IdSession`] for every live session that may
/// use voiceprints. Cheap to share.
pub struct VoiceprintMatcher {
    sync: Arc<IndexSync>,
    handle: Handle,
    ticks: SyncSender<Tick>,
    metrics: Arc<EngineMetrics>,
}

impl std::fmt::Debug for VoiceprintMatcher {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("VoiceprintMatcher").finish_non_exhaustive()
    }
}

impl VoiceprintMatcher {
    /// A matcher over `sync`; its session tasks run on `handle`'s runtime and its lookups on one
    /// OS thread of its own.
    ///
    /// # Errors
    ///
    /// [`LiveError::Failed`] when the thread cannot start.
    pub fn new(
        sync: Arc<IndexSync>,
        metrics: Arc<EngineMetrics>,
        handle: Handle,
    ) -> Result<Self, LiveError> {
        let ticks = worker::spawn(Arc::clone(&metrics))
            .map_err(|e| LiveError::Failed(format!("voiceprint matcher thread: {e}")))?;
        Ok(Self {
            sync,
            handle,
            ticks,
            metrics,
        })
    }
}

impl IdentityMatcher for VoiceprintMatcher {
    fn open(&self, cfg: &IdSessionCfg) -> Result<Box<dyn IdSession>, LiveError> {
        let core = SessionCore::new(cfg.identity_display, cfg.sink.clone());
        let cancel = CancellationToken::new();
        self.handle.spawn(
            SessionTask {
                core: Arc::clone(&core),
                sync: Arc::clone(&self.sync),
                metrics: Arc::clone(&self.metrics),
                owner: cfg.owner.clone(),
                token: cfg.session_token.clone(),
                cancel: cancel.clone(),
            }
            .run(),
        );
        Ok(Box::new(VoiceprintSession {
            core,
            ticks: self.ticks.clone(),
            metrics: Arc::clone(&self.metrics),
            cancel: cancel.clone(),
            _guard: cancel.drop_guard(),
        }))
    }
}

/// Gets a session its index, then keeps the screen true to it until the session ends. The lease
/// is held by this task, so the index is evictable once it ends.
struct SessionTask {
    core: Arc<SessionCore>,
    sync: Arc<IndexSync>,
    metrics: Arc<EngineMetrics>,
    owner: String,
    token: String,
    cancel: CancellationToken,
}

impl SessionTask {
    async fn run(self) {
        let began = Instant::now();
        let attached = tokio::select! {
            () = self.cancel.cancelled() => return,
            attached = self.sync.attach(&self.owner, &self.token) => attached,
        };
        self.metrics
            .live
            .session_start_seconds
            .get_or_create(&PhaseLabels {
                phase: StartPhase::Index,
            })
            .observe(began.elapsed().as_secs_f64());
        let attached = match attached {
            Ok(a) => a,
            Err(e) => {
                tracing::warn!(error = %e, "session runs without voiceprints");
                self.core.announce_off();
                return;
            }
        };
        let mut status = attached.entry.subscribe();
        self.core.set_entry(Arc::clone(&attached.entry));
        loop {
            self.core.reconcile(&attached.entry);
            tokio::select! {
                () = self.cancel.cancelled() => return,
                changed = status.changed() => if changed.is_err() { return },
            }
        }
    }
}

struct VoiceprintSession {
    core: Arc<SessionCore>,
    ticks: SyncSender<Tick>,
    metrics: Arc<EngineMetrics>,
    cancel: CancellationToken,
    _guard: DropGuard,
}

impl IdSession for VoiceprintSession {
    fn on_centroids(&mut self, at: SessionTime, speakers: &[SpeakerCentroid]) {
        let tick = Tick {
            core: Arc::clone(&self.core),
            at,
            speakers: speakers.to_vec(),
        };
        match self.ticks.try_send(tick) {
            Ok(()) => {}
            Err(TrySendError::Full(_)) => {
                self.metrics.live.voiceprint_ticks_dropped.inc();
            }
            Err(TrySendError::Disconnected(_)) => {
                tracing::error!("the voiceprint matcher thread is gone");
            }
        }
    }

    fn on_pin(&mut self, speaker: u32, profile_uuid: Option<&str>) {
        self.core.pin(speaker, profile_uuid);
    }

    fn on_stop(&mut self) {
        self.core.stop();
        self.cancel.cancel();
    }
}
