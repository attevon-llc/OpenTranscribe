//! The live share of the budget.
//!
//! Live transcription is interactive work and batch transcription is not, so they get the shape
//! schedulers give priority classes: a guaranteed share for the interactive class, and the batch
//! class using the slack and yielding when the interactive class needs more (Kubernetes
//! `PriorityClass` with preemption, "Pod Priority and Preemption"; vLLM's scheduler, which stops
//! admitting and preempts lower-priority sequences under KV-cache pressure, "Preemption" in its
//! optimization docs). Two books do it here:
//!
//! - **The live reserve** (`live.reserved_streams` sessions of `live.stream_vram_mb`): bytes
//!   committed for live sessions from the moment the card's governor is built. A live lease
//!   ([`super::Governor::lease_live`]) inside the reserve is always granted, without a budget or
//!   device check: its bytes were never available to batch work, so batch pressure or another
//!   process's growth (the NVML sampler shrinking the budget) cannot refuse it. A batch lease may
//!   not take the unused part of the reserve. Beyond the reserve a live lease is checked like any
//!   other.
//! - **Live claims** ([`LiveClaim`]): a live session admitted beyond the reserve on a full card
//!   claims its bytes while it waits for batch work to give way, and no batch lease may take
//!   claimed bytes, so memory a finishing batch unit gives back goes to the session, not to the
//!   next batch unit. Nothing running is interrupted: a claim only fences new batch leases.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use super::{Entry, EvictingGovernor, Lease, LeaseInfo, Ledger, VramError, lock};

impl EvictingGovernor {
    /// Sets the live reserve to `bytes` (module docs). Lowering it gives the difference to batch
    /// work at once; raising it never revokes a lease, it only stops batch leases from taking
    /// more until enough is given back.
    pub fn set_live_reserve(&self, bytes: u64) {
        // Under the ledger's lock, so no lease is judged against half a change.
        let ledger = lock(&self.ledger);
        let before = self.live_reserve.swap(bytes, Ordering::Relaxed);
        if bytes < before {
            ledger.released.notify_waiters();
        }
        if bytes != before {
            tracing::info!(
                reserve_mib = bytes.div_ceil(super::MIB),
                before_mib = before.div_ceil(super::MIB),
                "the live reserve is set: batch leases may not take it"
            );
        }
    }

    /// The live reserve, bytes.
    pub fn live_reserve(&self) -> u64 {
        self.live_reserve.load(Ordering::Relaxed)
    }

    /// Bytes waiting live sessions have claimed now.
    pub fn live_claimed(&self) -> u64 {
        self.live_claimed.load(Ordering::Relaxed)
    }

    /// What no batch lease may take: the unused live reserve plus the live claims.
    pub(super) fn held_for_live(&self, ledger: &Ledger) -> u64 {
        ledger
            .unused_reserve(self.live_reserve())
            .saturating_add(self.live_claimed())
    }

    /// A live session's lease (module docs): granted inside the reserve, checked beyond it.
    pub(super) fn lease_for_live(&self, info: LeaseInfo) -> Result<Lease, VramError> {
        let mut ledger = lock(&self.ledger);
        let reserve = self.live_reserve();
        let live_after = ledger.total(|e| e.live).saturating_add(info.bytes);
        if live_after <= reserve {
            return Ok(ledger.insert(&self.ledger, live_entry(info)));
        }
        let leased = ledger.total(|_| true);
        let usable = self.effective_budget();
        // Beyond the reserve the whole reserve is in use, so what is committed after the grant
        // is every lease plus this one.
        if leased.saturating_add(info.bytes) > usable {
            return Err(VramError::OverBudget {
                model: info.model,
                kind: info.kind,
                requested: info.bytes,
                leased,
                held: 0,
                usable,
            });
        }
        self.device_free_for(&info)?;
        Ok(ledger.insert(&self.ledger, live_entry(info)))
    }
}

fn live_entry(info: LeaseInfo) -> Entry {
    Entry {
        info,
        fixed: true,
        live: true,
    }
}

/// Bytes fenced off from batch leases while a live session waits for room
/// ([`super::Governor::claim_live`]); given back when dropped.
#[derive(Debug)]
#[must_use = "dropping a claim gives its bytes back to batch work at once"]
pub struct LiveClaim {
    claimed: Arc<AtomicU64>,
    bytes: u64,
}

impl LiveClaim {
    pub(super) fn new(claimed: Arc<AtomicU64>, bytes: u64) -> Self {
        claimed.fetch_add(bytes, Ordering::Relaxed);
        Self { claimed, bytes }
    }

    /// Bytes claimed.
    pub fn bytes(&self) -> u64 {
        self.bytes
    }
}

impl Drop for LiveClaim {
    fn drop(&mut self) {
        self.claimed.fetch_sub(self.bytes, Ordering::Relaxed);
    }
}
