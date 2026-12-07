//! The live-open cap (L4-D1, wave-4 plan section 12.3 and live prior-art plan section 2.8).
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
//! While at least one session is open the batch models run at their `live_open_max_batch`: the
//! count is published on a watch channel and [`drive_gates`] sets each runner's [`Gate`], which
//! the batcher reads when it forms a batch (so a batch already dispatched is never touched).
//! Priority follows from that order: live is admitted first, batch shrinks around it.

use std::fmt;
use std::sync::Arc;

use tokio::sync::watch;

use crate::governor::{Governor, Lease, ModelId, VramError};
use crate::runner::Gate;

/// What the cap is sized from.
#[derive(Debug, Clone)]
pub struct LiveOpenCapConfig {
    /// `live.max_streams`: the most sessions open at once. 0 admits none.
    pub max_sessions: u32,
    /// Device bytes one session holds (its streaming state), leased from the governor.
    pub session_bytes: u64,
    /// The model the lease is booked against.
    pub model: ModelId,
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
    /// The card cannot hold another session beside what is loaded.
    #[error("the GPU has no room for another live session: {0}")]
    NoVram(#[source] VramError),
}

impl LiveRefusal {
    /// A stable code for the wire and the metrics label.
    pub fn code(&self) -> &'static str {
        match self {
            Self::AtCapacity { .. } => "live_at_capacity",
            Self::NoVram(_) => "live_no_vram",
        }
    }
}

/// The live-open cap: admission and the open-session count.
pub struct LiveOpenCap {
    cfg: LiveOpenCapConfig,
    governor: Arc<dyn Governor>,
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
    /// A cap with no session open.
    pub fn new(cfg: LiveOpenCapConfig, governor: Arc<dyn Governor>) -> Arc<Self> {
        Arc::new(Self {
            cfg,
            governor,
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

    /// Admit a session, or say why not. The permit holds the session's slot and its lease; both
    /// go back when it is dropped.
    ///
    /// # Errors
    ///
    /// [`LiveRefusal`]: the slot count is reached, or the governor refuses the lease.
    pub fn admit(self: &Arc<Self>) -> Result<LivePermit, LiveRefusal> {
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
        match self
            .governor
            .lease_workspace(&self.cfg.model, self.cfg.session_bytes)
        {
            Ok(lease) => Ok(LivePermit {
                cap: Arc::clone(self),
                _lease: lease,
            }),
            Err(e) => {
                self.release();
                Err(LiveRefusal::NoVram(e))
            }
        }
    }

    fn release(&self) {
        self.open.send_modify(|n| *n = n.saturating_sub(1));
    }
}

/// One admitted session's slot and lease.
#[derive(Debug)]
#[must_use = "dropping a permit ends the session's slot"]
pub struct LivePermit {
    cap: Arc<LiveOpenCap>,
    _lease: Lease,
}

impl Drop for LivePermit {
    fn drop(&mut self) {
        self.cap.release();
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
