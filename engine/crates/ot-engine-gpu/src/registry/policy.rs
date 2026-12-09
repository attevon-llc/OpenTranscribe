//! The eviction and wait policy, over the registry's entries. Every
//! function here runs with the registry's lock held.

use std::time::{Duration, Instant};

use ot_engine_core::Class;

use super::{
    Entries, Entry, FailureReason, LoadFailure, ModelState, RegistryError, Shared, can_evict_for,
    lease_fitting,
};
use crate::governor::{EvictReason, Governor, Lease, MIB, ModelId, Residency};

/// The shortest retry hint, so a caller never spins.
pub(super) const MIN_RETRY: Duration = Duration::from_millis(50);
/// The hint when nothing on the card will become evictable by itself (work in flight).
const BUSY_RETRY: Duration = Duration::from_secs(1);
/// The hint when a model can never fit: nothing changes by itself within a minute.
pub(super) const NO_ROOM_RETRY: Duration = Duration::from_secs(60);

/// The answer for a model that cannot load now: [`RegistryError::Wait`] inside
/// `admission.load_wait_s`, [`RegistryError::ResourceExhausted`] after it.
pub(super) fn wait(
    shared: &Shared,
    entries: &Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> RegistryError {
    let retry_after = retry_hint(shared, entries, id, waiting_since, now);
    if now.saturating_duration_since(waiting_since) >= shared.settings.load_wait {
        RegistryError::ResourceExhausted {
            model: id.clone(),
            retry_after,
            room: entries
                .get(id)
                .map_or_else(|| shared.gov.room(0), |e| shared.gov.room(least_need(e))),
        }
    } else {
        RegistryError::Wait {
            model: id.clone(),
            retry_after,
        }
    }
}

/// When an idle lazy model next becomes evictable for `id`: at the end of its minimum
/// residency, or once the request has waited twice `id`'s measured load time.
fn retry_hint(
    shared: &Shared,
    entries: &Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> Duration {
    let load_time = entries.get(id).and_then(|e| e.load_time);
    let waived_at = load_time.map(|t| waiting_since + t.saturating_mul(2));
    entries
        .iter()
        .filter(|(k, e)| *k != id && is_idle_lazy(e))
        .map(|(_, e)| {
            let resident_until = e.last_used + shared.settings.min_residency;
            waived_at.map_or(resident_until, |w| resident_until.min(w))
        })
        .min()
        .map_or(BUSY_RETRY, |at| at.saturating_duration_since(now))
        .max(MIN_RETRY)
}

fn is_idle_lazy(e: &Entry) -> bool {
    e.state == ModelState::Ready && e.residency == Residency::Lazy && e.work == 0
}

/// `registry.load_order`: an earlier pinned model loads first, and a later model already on the
/// card is evicted first if it is idle and lazy (the order is a correctness rule, so its
/// minimum residency does not apply).
pub(super) fn check_order(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> Result<(), RegistryError> {
    let Some(pos) = entries.get(id).and_then(|e| e.order) else {
        return Ok(());
    };
    let mut to_evict = Vec::new();
    for (k, e) in entries.iter() {
        let Some(other) = e.order else { continue };
        let earlier_not_ready =
            other < pos && e.residency == Residency::Pinned && e.state != ModelState::Ready;
        let later_resident = other > pos && e.state != ModelState::Absent;
        if earlier_not_ready || (later_resident && !is_idle_lazy(e)) {
            if later_resident && e.residency == Residency::Pinned {
                return Err(RegistryError::LoadOrder {
                    model: id.clone(),
                    loaded_after: k.clone(),
                });
            }
            return Err(wait(shared, entries, id, waiting_since, now));
        }
        if later_resident {
            to_evict.push(k.clone());
        }
    }
    for k in to_evict {
        unload(shared, entries, &k, Some(EvictReason::Room));
    }
    Ok(())
}

/// The weights lease of `id`, evicting per rule 3 when the governor says eviction can help.
/// Room is made for the weights and what the adapter leases itself on the load
/// ([`super::ModelLoader::load_bytes`]), so a load is not started into memory it cannot finish in.
///
/// A model that can be served at a smaller batch ([`super::ModelLoader::fit`]) gets the largest
/// that fits once eviction has given back what it can toward its largest size; nothing is
/// evicted when not even its smallest could be held.
pub(super) fn weights_with_room(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> Option<Lease> {
    let e = entries.get(id)?;
    let need = load_need(e);
    if shared.gov.available_bytes() < need {
        if !can_evict_for(&shared.gov, least_need(e)) {
            return None;
        }
        let waived = waived(shared, e, waiting_since, now);
        evict(shared, entries, (need, EvictReason::Room), Some(id), waived);
    }
    lease_fitting(&shared.gov, id, entries.get(id)?)
}

/// After the adapter's allocator refused a load the governor's books had room for (the
/// device holds less than they say: fragmentation, memory nobody leased): give back idle
/// memory worth another whole load of `id` beyond what is available now. Returns whether
/// anything was given back, so the load is worth trying once more.
pub(super) fn evict_after_oom(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> bool {
    let Some(e) = entries.get(id) else {
        return false;
    };
    let need = load_need(e);
    let waived = waived(shared, e, waiting_since, now);
    let before = shared.gov.available_bytes();
    evict(
        shared,
        entries,
        (before.saturating_add(need), EvictReason::Room),
        Some(id),
        waived,
    );
    shared.gov.available_bytes() > before
}

/// Records why `id`'s load did not succeed; the next load that does clears it.
pub(super) fn record_failure(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    reason: FailureReason,
    err: &RegistryError,
) {
    let Some(e) = entries.get_mut(id) else { return };
    tracing::warn!(model = %id, %reason, error = %err, "a model could not be loaded");
    e.failure = Some(LoadFailure {
        reason,
        message: err.to_string(),
        at: shared.clock.now(),
    });
    shared.gov.events().load_failed(id, reason);
}

/// Weights at the model's largest size plus what the adapter leases itself on its load.
pub(super) fn load_need(e: &Entry) -> u64 {
    e.loader
        .weights_bytes()
        .saturating_add(e.loader.load_bytes())
}

/// [`load_need`] at the model's smallest size ([`super::ModelLoader::min_weights_bytes`]): what
/// a load needs at the least, the figure a refusal names.
pub(super) fn least_need(e: &Entry) -> u64 {
    e.loader
        .min_weights_bytes()
        .saturating_add(e.loader.load_bytes())
}

/// Whether the request has waited long enough to lift the minimum residency of the models it
/// would evict: more than twice `e`'s measured load time, or `admission.load_wait_s`, where it
/// would otherwise be refused. A model that has never loaded has no measured time, and refusing
/// its request while an idle model sits on the memory it needs starves it for as long as that
/// model is used now and then.
fn waived(shared: &Shared, e: &Entry, waiting_since: Instant, now: Instant) -> bool {
    let waited = now.saturating_duration_since(waiting_since);
    waited >= shared.settings.load_wait || e.load_time.is_some_and(|t| waited > t.saturating_mul(2))
}

/// A workspace for a `class`-item unit: the cached one if it is big enough, else a new lease,
/// evicting per rule 3 first if needed. A refusal lowers the model's batch-class cap.
pub(super) fn take_workspace(
    shared: &Shared,
    id: &ModelId,
    class: u32,
) -> Result<Lease, RegistryError> {
    let mut entries = shared.lock();
    let e = entries
        .get_mut(id)
        .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
    let need = e.loader.workspace_bytes(class);
    if let Some(cached) = e.workspace.take()
        && cached.bytes() >= need
    {
        return Ok(cached);
    }
    if let Ok(lease) = shared.gov.lease_workspace(id, need) {
        return Ok(lease);
    }
    if can_evict_for(&shared.gov, need) {
        evict(
            shared,
            &mut entries,
            (need, EvictReason::Workspace),
            Some(id),
            false,
        );
        if let Ok(lease) = shared.gov.lease_workspace(id, need) {
            return Ok(lease);
        }
    }
    let class_cap = shared.gov.class_cap(id).shrink_below(class);
    Err(RegistryError::Shrink {
        model: id.clone(),
        class,
        class_cap,
    })
}

/// Rule 3: give back idle cached workspaces (least recently used first), then the weights of
/// idle lazy models past their minimum residency (or any idle lazy model when `waived`), until
/// `needed` bytes are available. Never touches `exclude`, a pinned model or a model with work.
/// Returns whether `needed` bytes are now available. `reason` is what the room is for, as the
/// eviction counter records it.
pub(super) fn evict(
    shared: &Shared,
    entries: &mut Entries,
    (needed, reason): (u64, EvictReason),
    exclude: Option<&ModelId>,
    waived: bool,
) -> bool {
    let now = shared.clock.now();
    let room = |shared: &Shared| shared.gov.available_bytes() >= needed;
    let mut cached: Vec<(Instant, ModelId)> = entries
        .iter()
        .filter(|(_, e)| e.workspace.is_some())
        .map(|(k, e)| (e.last_used, k.clone()))
        .collect();
    cached.sort();
    for (_, k) in cached {
        if room(shared) {
            return true;
        }
        if let Some(e) = entries.get_mut(&k) {
            e.workspace = None;
        }
    }
    let min_residency = shared.settings.min_residency;
    let lazy: Vec<ModelId> = idle_lazy_in_order(entries, exclude)
        .into_iter()
        .filter(|k| {
            entries.get(k).is_some_and(|e| {
                waived || now.saturating_duration_since(e.last_used) >= min_residency
            })
        })
        .collect();
    for k in lazy {
        if room(shared) {
            return true;
        }
        unload(shared, entries, &k, Some(reason));
    }
    room(shared)
}

/// The idle lazy models other than `exclude`, in eviction order: the lowest
/// class first (backfill, bulk, interactive, live), the least recently used first within it.
pub(super) fn idle_lazy_in_order(entries: &Entries, exclude: Option<&ModelId>) -> Vec<ModelId> {
    let mut lazy: Vec<(usize, Instant, ModelId)> = entries
        .iter()
        .filter(|(k, e)| Some(*k) != exclude && is_idle_lazy(e))
        .map(|(k, e)| (eviction_rank(e.class), e.last_used, k.clone()))
        .collect();
    lazy.sort();
    lazy.into_iter().map(|(_, _, k)| k).collect()
}

/// Evicted first at 0: backfill, then bulk, interactive and live.
const fn eviction_rank(class: Class) -> usize {
    match class {
        Class::Backfill => 0,
        Class::Bulk => 1,
        Class::Interactive => 2,
        Class::Live => 3,
    }
}

/// Unload one idle model: the adapter frees its memory, its leases are given back, and what the
/// process still holds but no allocation uses is given back to the device
/// ([`crate::EvictingGovernor::release_unused`]). `reason` is `None` for a model unregistered
/// because its files are removed, which is not an eviction. Logs one line per unload.
pub(super) fn unload(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    reason: Option<EvictReason>,
) {
    let Some(e) = entries.get_mut(id) else { return };
    e.state = ModelState::Evicting;
    let model = e.model.take();
    let weights = e.weights.take();
    let workspace = e.workspace.take();
    let lease_bytes =
        weights.as_ref().map_or(0, Lease::bytes) + workspace.as_ref().map_or(0, Lease::bytes);
    let started = shared.clock.now();
    if let Some(model) = model {
        e.loader.unload(model);
    }
    drop((weights, workspace));
    let released = shared.gov.release_unused();
    e.state = ModelState::Absent;
    let took = shared.clock.now().saturating_duration_since(started);
    tracing::info!(
        model = %id,
        reason = reason.map_or("unregistered", EvictReason::as_str),
        lease_mib = lease_bytes.div_ceil(MIB),
        took_ms = took.as_millis(),
        released_mib = released / MIB,
        "model unloaded"
    );
    if let Some(reason) = reason {
        shared.gov.events().evicted(id, reason);
    }
    shared.gov.events().model_loaded(id, false);
}
