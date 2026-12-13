//! The registry's log of a load waiting for device memory: one warning when a model first waits,
//! one summary when the wait ends (served or refused). A caller that asks again on every piece of
//! audio would otherwise log at its own rate (REALAPP, 2026-12-08: 1442 lines in 30 s while a live
//! session waited for Nemotron).

use std::time::Instant;

use super::{RegistryError, Shared, policy};
use crate::governor::{MIB, ModelId};

/// A wait in progress for one model's load.
pub(super) struct Waiting {
    since: Instant,
    refusals: u32,
}

/// Records the answer `acquire` gave for `id`: the first wait is logged with the figures, later
/// ones are counted, and the end of the wait is logged once with how long it took.
pub(super) fn note<T>(shared: &Shared, id: &ModelId, answer: &Result<T, RegistryError>) {
    let now = shared.clock.now();
    let mut entries = shared.lock();
    let Some(e) = entries.get_mut(id) else { return };
    if let Err(RegistryError::Wait { retry_after, .. }) = answer {
        if let Some(w) = e.waiting.as_mut() {
            w.refusals = w.refusals.saturating_add(1);
            return;
        }
        let room = shared.gov.room(policy::least_need(e));
        let idle = policy::reclaimable(shared, &entries, id, false, now);
        let Some(e) = entries.get_mut(id) else { return };
        tracing::warn!(
            model = %id,
            class = ?e.class,
            need_mib = room.need_bytes.div_ceil(MIB),
            available_mib = shared.gov.available_bytes() / MIB,
            leased_mib = room.leased_bytes.div_ceil(MIB),
            evictable_mib = room.evictable_bytes / MIB,
            idle_mib = idle / MIB,
            retry_after_ms = u64::try_from(retry_after.as_millis()).unwrap_or(u64::MAX),
            "a model is waiting for device memory (logged once per load; a summary follows)"
        );
        e.waiting = Some(Waiting {
            since: now,
            refusals: 1,
        });
    } else if let Some(w) = e.waiting.take() {
        tracing::info!(
            model = %id,
            waited_ms = u64::try_from(now.saturating_duration_since(w.since).as_millis())
                .unwrap_or(u64::MAX),
            refusals = w.refusals,
            served = answer.is_ok(),
            "a model waited for device memory"
        );
    }
}
