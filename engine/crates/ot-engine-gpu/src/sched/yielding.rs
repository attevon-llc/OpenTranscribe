//! Batch work yields to live sessions.
//!
//! A session's lease comes from the live reserve first ([`crate::governor`]'s `live` module), so
//! up to `live.reserved_streams` sessions are admitted whatever batch work holds. A session
//! beyond the reserve on a full card asks batch work to give way, cheapest first, and stops at the
//! first step after which its lease is granted:
//!
//! 1. **Evict** ([`BatchYield::evict_idle`]): cached workspaces no unit uses and idle lazy models
//!    are unloaded, whatever their minimum residency (live outranks every batch class). A model
//!    with queued or running work is never touched.
//! 2. **Shrink** ([`BatchYield::shrink_batch`]): every model with work halves its batch-class cap,
//!    so its next unit leases a smaller workspace. The unit running now keeps its own.
//! 3. **Wait** (`live.yield_wait_ms`): the session claims its bytes ([`crate::governor::LiveClaim`]),
//!    so no batch lease can take them, and waits for a lease to be given back
//!    ([`crate::governor::Governor::released`], a signal, not a poll); a unit that ends while the
//!    claim stands gives its workspace back instead of caching it. The wait is bounded.
//!
//! Nothing is stopped mid-kernel: every step acts on idle memory or on the next unit. Only when
//! all three fail is the session refused, and the refusal says what was tried ([`Yielded`]).
//! This is priority with preemption at unit boundaries: Kubernetes' scheduler preempts
//! lower-priority pods for a pending higher-priority one ("Pod Priority and Preemption"), and
//! vLLM's scheduler preempts lower-priority sequences under KV-cache pressure rather than
//! refusing new ones ("Preemption", vLLM optimization docs); neither interrupts a step that is
//! running.

use std::fmt;
use std::sync::Arc;
use std::time::Duration;

use super::{LiveOpenCap, LiveRefusal};
use crate::governor::{Lease, ModelId, VramError};

/// What batch work on a card can do to give way to a live session (`sched/yielding.rs`). The
/// card's model registry implements it.
pub trait BatchYield: Send + Sync {
    /// Step 1: give back cached workspaces no unit uses and unload idle lazy models, whatever
    /// their minimum residency, until `bytes` more fit (or nothing idle is left). Returns the
    /// models unloaded. Blocking: an adapter frees its memory on the calling thread.
    fn evict_idle(&self, bytes: u64) -> Vec<ModelId>;

    /// Step 2: halve the batch-class cap of every model with queued or running work, below the
    /// size of its last unit. Returns each model and its cap after.
    fn shrink_batch(&self) -> Vec<(ModelId, u32)>;
}

/// The step after which a session's lease was granted.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum YieldStep {
    /// Idle models or cached workspaces were given back.
    Evict,
    /// Batch caps were halved (a unit gave its memory back meanwhile).
    Shrink,
    /// A batch unit ended and gave its memory back during the bounded wait.
    Wait,
}

/// What batch work gave way for one session (`sched/yielding.rs`); empty when the session fit at
/// once.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Yielded {
    /// Models unloaded at step 1.
    pub evicted: Vec<ModelId>,
    /// Models whose batch cap was halved at step 2, with the cap after.
    pub shrunk: Vec<(ModelId, u32)>,
    /// How long step 3 waited; `None` when it did not run.
    pub waited: Option<Duration>,
    /// The step that made room; `None` when none did (or none was needed).
    pub by: Option<YieldStep>,
}

impl fmt::Display for Yielded {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let names = |ids: &mut dyn Iterator<Item = String>| ids.collect::<Vec<_>>().join(", ");
        let models = if self.evicted.len() == 1 {
            "model"
        } else {
            "models"
        };
        write!(
            f,
            "batch work gave way first: {} idle {models} unloaded ({}), batch caps halved ({}), ",
            self.evicted.len(),
            names(&mut self.evicted.iter().map(ToString::to_string)),
            names(&mut self.shrunk.iter().map(|(id, cap)| format!("{id} to {cap}"))),
        )?;
        match self.waited {
            Some(w) => write!(f, "waited {} ms for a batch unit to end", w.as_millis()),
            None => f.write_str("no wait"),
        }
    }
}

impl LiveOpenCap {
    /// The session's lease: at once (inside the live reserve, or where it fits), or after batch
    /// work gave way (`sched/yielding.rs`).
    pub(super) async fn lease_or_yield(&self) -> Result<(Lease, Yielded), LiveRefusal> {
        let mut yielded = Yielded::default();
        let error = match self.try_lease() {
            Ok(lease) => return Ok((lease, yielded)),
            Err(e) => e,
        };
        let Some(batch) = self.batch.clone() else {
            return Err(LiveRefusal::NoVram {
                error,
                yielded: Box::new(yielded),
            });
        };
        let bytes = self.cfg.session_bytes;
        let evicting = Arc::clone(&batch);
        yielded.evicted = tokio::task::spawn_blocking(move || evicting.evict_idle(bytes))
            .await
            .unwrap_or_else(|e| {
                tracing::warn!(error = %e, "evicting idle models for a live session failed");
                Vec::new()
            });
        if let Ok(lease) = self.try_lease() {
            return Ok(granted(lease, yielded, YieldStep::Evict));
        }
        yielded.shrunk = batch.shrink_batch();
        if let Ok(lease) = self.try_lease() {
            return Ok(granted(lease, yielded, YieldStep::Shrink));
        }
        self.wait_for_room(yielded).await
    }

    fn try_lease(&self) -> Result<Lease, VramError> {
        self.governor
            .lease_live(&self.cfg.model, self.cfg.session_bytes)
    }

    /// Step 3: under a claim, re-try the lease each time one is given back, until
    /// `live.yield_wait_ms` has passed.
    async fn wait_for_room(&self, mut yielded: Yielded) -> Result<(Lease, Yielded), LiveRefusal> {
        let _claim = self.governor.claim_live(self.cfg.session_bytes);
        let released = self.governor.released();
        let started = tokio::time::Instant::now();
        let deadline = started + self.cfg.yield_wait;
        let error = loop {
            // Registered before the check, so a release between the check and the await wakes it.
            let notified = released.notified();
            tokio::pin!(notified);
            notified.as_mut().enable();
            match self.try_lease() {
                Ok(lease) => {
                    yielded.waited = Some(started.elapsed());
                    return Ok(granted(lease, yielded, YieldStep::Wait));
                }
                Err(e) => {
                    if tokio::time::timeout_at(deadline, notified).await.is_err() {
                        break e;
                    }
                }
            }
        };
        yielded.waited = Some(started.elapsed());
        Err(LiveRefusal::NoVram {
            error,
            yielded: Box::new(yielded),
        })
    }
}

fn granted(lease: Lease, mut yielded: Yielded, by: YieldStep) -> (Lease, Yielded) {
    yielded.by = Some(by);
    tracing::info!(step = ?by, %yielded, "a live session was admitted after batch work gave way");
    (lease, yielded)
}
