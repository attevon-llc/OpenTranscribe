//! A lazy model leased below its largest size grows back (review plan GS-R R3). Its lease is
//! fixed for its residency ([`super::ModelLoader::fit`] chose the batch), so a model loaded small
//! while the card was full (REALAPP, 2026-12-08: medium.en at batch 1, 2249 of 5695 MiB) would
//! otherwise stay small until it is evicted. When a request finds it idle and the room for a
//! larger lease is free, it is unloaded and loaded again at that size; at most once per
//! `registry.min_residency_s`, so a card that stays tight does not reload it over and over.

use std::time::Instant;

use super::{Entries, Shared, policy};
use crate::governor::{EvictReason, Lease, MIB, ModelId, Residency};

/// `id` taken off the books to be loaded again larger, when that is due now.
pub(super) fn due(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    now: Instant,
) -> Option<policy::Unloading> {
    let e = entries.get(id)?;
    if e.work != 0 || e.residency != Residency::Lazy {
        return None;
    }
    let leased = e.weights.as_ref().map(Lease::bytes)?;
    if leased >= e.loader.weights_bytes()
        || e.regrown_at
            .is_some_and(|t| now.saturating_duration_since(t) < shared.settings.min_residency)
    {
        return None;
    }
    let room = shared
        .gov
        .available_bytes()
        .saturating_add(leased)
        .checked_sub(e.loader.load_bytes())?;
    let larger = e.loader.fit(room)?;
    if larger.bytes <= leased {
        return None;
    }
    tracing::info!(
        model = %id,
        leased_mib = leased.div_ceil(MIB),
        larger_mib = larger.bytes.div_ceil(MIB),
        batch = larger.batch,
        "a model leased below its largest batch is loaded again larger: it is idle and the room is free"
    );
    entries.get_mut(id)?.regrown_at = Some(now);
    policy::take_for_unload(entries, id, Some(EvictReason::Room))
}
