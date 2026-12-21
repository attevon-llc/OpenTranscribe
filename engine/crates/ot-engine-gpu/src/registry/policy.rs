//! The eviction and wait policy, over the registry's entries. Every function here runs with the
//! registry's lock held; an adapter's unload never does ([`Unloading`]).
//!
//! **How long an idle model holds its memory.** An idle lazy model (no queued or running work)
//! gives way to a waiting load once it has been idle for twice its own measured load time, at most
//! `registry.min_residency_s`: the cost of loading it again if it is asked for next, so a waiter
//! pays at most that before an idle model makes room and two models asked for in turn do not
//! thrash (the ski-rental bound, at most twice the best choice in hindsight). Ollama does the same
//! without a hold at all ("as prior models become idle, one or more will be unloaded to make
//! room", <https://docs.ollama.com/faq>); vLLM's multi-LoRA cache evicts the least recently used
//! adapter. A waiter of a higher class (live over interactive over bulk over backfill) does not
//! wait for a hold, and nor does any waiter once it has waited twice its own load time (measured,
//! or estimated from its bytes at the card's last measured load rate) or `admission.load_wait_s`.
//! Work in flight always holds a model.
//!
//! **Nothing is evicted for a load it does not make room for.** Before it evicts, a load counts
//! what can be given back for it now ([`reclaimable`]: cached workspaces and the idle lazy models
//! that give way to it); when that and the free room together are less than its smallest size it
//! waits and every model stays. The governor's evictable figure is no guide here: it counts the
//! weights of models at work too. The free room never includes the live reserve.

use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_core::Class;

use super::{
    Entries, Entry, FailureReason, LoadFailure, LoadedModel, ModelLoader, ModelState,
    RegistryError, Shared, can_evict_for, exclusive, lease_fitting,
};
use crate::governor::{EvictReason, Governor, Lease, MIB, ModelId, Residency};

/// The shortest retry hint, so a caller never spins.
pub(super) const MIN_RETRY: Duration = Duration::from_millis(50);
/// The hint when nothing on the card will become evictable by itself (work in flight).
pub(super) const BUSY_RETRY: Duration = Duration::from_secs(1);
/// The load rate assumed before a load has been measured on this card (review plan GS-R R1).
pub(super) const SEED_LOAD_RATE: u64 = 500 * MIB;

/// A model taken off the books under the lock, to be unloaded outside it by [`finish_unloads`]:
/// another model's work bookkeeping never waits on this model's free (review plan GS-R R4).
pub(super) struct Unloading {
    id: ModelId,
    /// What the room is for, as the eviction counter records it; `None` for a model unregistered
    /// because its files are removed, which is not an eviction.
    reason: Option<EvictReason>,
    loader: Arc<dyn ModelLoader>,
    model: Option<Arc<dyn LoadedModel>>,
    leases: (Option<Lease>, Option<Lease>),
}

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
            idle_bytes: reclaimable(shared, entries, id, true, now),
        }
    } else {
        RegistryError::Wait {
            model: id.clone(),
            retry_after,
        }
    }
}

/// When an idle model that holds against `id` next gives way: at the end of its hold, or once
/// the request has waited twice `id`'s load time.
fn retry_hint(
    shared: &Shared,
    entries: &Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> Duration {
    let waiter = entries.get(id);
    let waived_at = waiter.map(|e| waiting_since + load_time(shared, e).saturating_mul(2));
    entries
        .iter()
        .filter(|(k, e)| *k != id && is_idle_lazy(e) && !outranks(waiter, e))
        .map(|(_, e)| {
            let held_until = e.last_used + hold(shared, e);
            waived_at.map_or(held_until, |w| held_until.min(w))
        })
        .min()
        .map_or(BUSY_RETRY, |at| at.saturating_duration_since(now))
        .max(MIN_RETRY)
}

pub(super) fn is_idle_lazy(e: &Entry) -> bool {
    e.state == ModelState::Ready && e.residency == Residency::Lazy && e.work == 0
}

/// How long an idle model holds its memory after its last use: twice its measured load time, at
/// most `registry.min_residency_s` (module docs).
pub(super) fn hold(shared: &Shared, e: &Entry) -> Duration {
    let cap = shared.settings.min_residency;
    e.load_time.map_or(cap, |t| t.saturating_mul(2).min(cap))
}

/// Whether the waiter `waiter` ranks above the idle model `idle` ([`rank`]).
fn outranks(waiter: Option<&Entry>, idle: &Entry) -> bool {
    waiter.is_some_and(|w| rank(w) > rank(idle))
}

/// Whether the idle model `idle` may be evicted now for `waiter`.
fn gives_way(
    shared: &Shared,
    waiter: Option<&Entry>,
    idle: &Entry,
    waived: bool,
    now: Instant,
) -> bool {
    waived
        || outranks(waiter, idle)
        || now.saturating_duration_since(idle.last_used) >= hold(shared, idle)
}

/// `e`'s load time: measured if it has loaded in this process, else estimated from the bytes
/// its load needs at the card's last measured load rate ([`SEED_LOAD_RATE`] before any).
fn load_time(shared: &Shared, e: &Entry) -> Duration {
    e.load_time.unwrap_or_else(|| {
        let rate = shared.load_rate().max(1);
        Duration::from_secs_f64(load_need(e) as f64 / rate as f64)
    })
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
) -> Result<Vec<Unloading>, RegistryError> {
    let Some(pos) = entries.get(id).and_then(|e| e.order) else {
        return Ok(Vec::new());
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
    Ok(to_evict
        .iter()
        .filter_map(|k| take_for_unload(entries, k, Some(EvictReason::Room)))
        .collect())
}

/// What [`weights_with_room`] found.
pub(super) enum Room {
    /// The weights lease, sized by the model's fit.
    Lease(Lease),
    /// Models to unload (outside the lock) before asking again.
    Unload(Vec<Unloading>),
    /// No room yet: answer [`wait`].
    Wait,
}

/// The weights lease of `id`, evicting per rule 3 when the governor says eviction can help.
/// Room is made for the weights and what the adapter leases itself on the load
/// ([`super::ModelLoader::load_bytes`]), so a load is not started into memory it cannot finish in.
///
/// A model that can be served at a smaller batch ([`super::ModelLoader::fit`]) gets the largest
/// that fits once eviction has given back what it can toward its largest size; nothing is
/// evicted when not even its smallest could be held. Its lease is fixed for its residency, so
/// while an idle model inside its hold is all that stands between it and a larger batch it waits
/// for that hold (at most twice that model's load time) rather than run its whole residency small.
pub(super) fn weights_with_room(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> Room {
    let Some(e) = entries.get(id) else {
        return Room::Wait;
    };
    let need = load_need(e);
    let available = shared.gov.available_bytes();
    if available < need {
        let waived = waived(shared, e, waiting_since, now);
        // Evict nothing unless what can be given back now makes room for the smallest size: an
        // idle model unloaded for a load that still does not fit is reloaded by its own next
        // request (RR13 step 5d: turbo unloaded and reloaded 53 times for a Parakeet load 154 MiB
        // short, while the rest of the "evictable" figure was a live model at work).
        if available.saturating_add(reclaimable(shared, entries, id, waived, now)) < least_need(e) {
            return Room::Wait;
        }
        let victims = evict(shared, entries, (need, EvictReason::Room), Some(id), waived);
        if !victims.is_empty() {
            return Room::Unload(victims);
        }
        if !waived && held_room_buys_a_larger_lease(shared, entries, id, now) {
            return Room::Wait;
        }
    }
    entries
        .get(id)
        .and_then(|e| lease_fitting(&shared.gov, id, e))
        .map_or(Room::Wait, Room::Lease)
}

/// Whether the bytes idle models hold against `id` inside their hold would let `id` lease more
/// than the room available now.
fn held_room_buys_a_larger_lease(
    shared: &Shared,
    entries: &Entries,
    id: &ModelId,
    now: Instant,
) -> bool {
    let Some(waiter) = entries.get(id) else {
        return false;
    };
    let held: u64 = entries
        .iter()
        .filter(|(k, e)| {
            *k != id && is_idle_lazy(e) && !gives_way(shared, Some(waiter), e, false, now)
        })
        .map(|(_, e)| lease_bytes(e.weights.as_ref()) + lease_bytes(e.workspace.as_ref()))
        .sum();
    if held == 0 {
        return false;
    }
    let fit = |room: u64| {
        room.checked_sub(waiter.loader.load_bytes())
            .and_then(|r| waiter.loader.fit(r))
            .map(|f| f.bytes)
    };
    let free = shared.gov.available_bytes();
    fit(free.saturating_add(held)) > fit(free)
}

fn lease_bytes(lease: Option<&Lease>) -> u64 {
    lease.map_or(0, Lease::bytes)
}

/// After the adapter's allocator refused a load the governor's books had room for (the
/// device holds less than they say: fragmentation, memory nobody leased): give back idle
/// memory worth another whole load of `id` beyond what is available now. Returns the models to
/// unload; none means the load is not worth trying again.
pub(super) fn evict_after_oom(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    waiting_since: Instant,
    now: Instant,
) -> Vec<Unloading> {
    let Some(e) = entries.get(id) else {
        return Vec::new();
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
    )
}

/// Bytes [`evict`] could give back for the waiter `id` now: every cached workspace, and the
/// weights of each idle lazy model that gives way to it (past its hold, of a lower class, or any
/// when `waived`). A model with work in flight is not counted, nor its weights: the registry never
/// evicts it, though the governor's [`crate::Room::evictable_bytes`] counts them. Nor is the kept
/// member of a chosen group for a model loaded only while used ([`super::exclusive::shielded`]).
pub(super) fn reclaimable(
    shared: &Shared,
    entries: &Entries,
    id: &ModelId,
    waived: bool,
    now: Instant,
) -> u64 {
    let waiter = entries.get(id);
    entries
        .iter()
        .filter(|(k, _)| *k != id)
        .map(|(k, e)| {
            let weights = if is_idle_lazy(e)
                && gives_way(shared, waiter, e, waived, now)
                && !exclusive::shielded(entries, waiter, k)
            {
                lease_bytes(e.weights.as_ref())
            } else {
                0
            };
            weights.saturating_add(lease_bytes(e.workspace.as_ref()))
        })
        .fold(0, u64::saturating_add)
}

/// [`RegistryError::NoRoom`] when `id` (entry `e`) cannot be held even with every evictable lease
/// given back, not even at its smallest size: only a bigger budget or fewer pinned models makes
/// room, so a load is refused at once instead of waiting `admission.load_wait_s` for room that
/// never comes. Logged with the figures.
pub(super) fn never_fits(shared: &Shared, id: &ModelId, e: &Entry) -> Option<RegistryError> {
    let room = shared.gov.room(least_need(e));
    if !room.never_fits() {
        return None;
    }
    tracing::warn!(
        model = %id,
        need_bytes = room.need_bytes,
        budget_bytes = room.budget_bytes,
        leased_bytes = room.leased_bytes,
        evictable_bytes = room.evictable_bytes,
        "a model cannot be held under the VRAM budget, not even at its smallest batch: raise gpu.vram_budget_mb or unpin models"
    );
    Some(RegistryError::NoRoom {
        model: id.clone(),
        room,
    })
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

/// Whether the request has waited long enough that no hold stands against it: twice `e`'s load
/// time (measured, or estimated for a model that has not loaded in this process), or
/// `admission.load_wait_s`, where it would otherwise be refused.
fn waived(shared: &Shared, e: &Entry, waiting_since: Instant, now: Instant) -> bool {
    let waited = now.saturating_duration_since(waiting_since);
    waited >= shared.settings.load_wait || waited > load_time(shared, e).saturating_mul(2)
}

/// A workspace for a `class`-item unit from the cached one or the governor, or the bytes it needs
/// and the idle models to unload (outside the lock) before asking once more. The unit is ready to run on a resident
/// model, so no hold stands against it (REALAPP bug 1: a Parakeet unit refused beside three idle
/// models).
pub(super) fn workspace_or_room(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    class: u32,
) -> Result<Result<Lease, (u64, Vec<Unloading>)>, RegistryError> {
    let e = entries
        .get_mut(id)
        .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
    let need = e.loader.workspace_bytes(class);
    e.unit_class = class;
    if let Some(cached) = e.workspace.take()
        && cached.bytes() >= need
    {
        return Ok(Ok(cached));
    }
    if let Ok(lease) = shared.gov.lease_workspace(id, need) {
        return Ok(Ok(lease));
    }
    if !can_evict_for(&shared.gov, need) {
        return Ok(Err((need, Vec::new())));
    }
    let unloading = evict(
        shared,
        entries,
        (need, EvictReason::Workspace),
        Some(id),
        true,
    );
    Ok(Err((need, unloading)))
}

/// Rule 3: give back idle cached workspaces (least recently used first), then take off the books
/// the idle lazy models that give way to `waiter` (past their hold, of a lower class, or any when
/// `waived`) until `needed` bytes would be available once they are unloaded. Never touches
/// `waiter`, a pinned model, a model with work, or the kept member of a chosen group when `waiter`
/// is loaded only while used ([`super::exclusive::shielded`]). Returns the models to unload; `reason` is what
/// the room is for, as the eviction counter records it.
pub(super) fn evict(
    shared: &Shared,
    entries: &mut Entries,
    (needed, reason): (u64, EvictReason),
    waiter: Option<&ModelId>,
    waived: bool,
) -> Vec<Unloading> {
    let now = shared.clock.now();
    let mut cached: Vec<(Instant, ModelId)> = entries
        .iter()
        .filter(|(_, e)| e.workspace.is_some())
        .map(|(k, e)| (e.last_used, k.clone()))
        .collect();
    cached.sort();
    for (_, k) in cached {
        if shared.gov.available_bytes() >= needed {
            return Vec::new();
        }
        if let Some(e) = entries.get_mut(&k) {
            e.workspace = None;
        }
    }
    let waiter_entry = waiter.and_then(|id| entries.get(id));
    let lazy: Vec<ModelId> = idle_lazy_in_order(entries, waiter)
        .into_iter()
        .filter(|k| {
            entries
                .get(k)
                .is_some_and(|e| gives_way(shared, waiter_entry, e, waived, now))
                && !exclusive::shielded(entries, waiter_entry, k)
        })
        .collect();
    let mut freed = 0u64;
    let mut victims = Vec::new();
    for k in lazy {
        if shared.gov.available_bytes().saturating_add(freed) >= needed {
            break;
        }
        if let Some(v) = take_for_unload(entries, &k, Some(reason)) {
            freed = freed.saturating_add(
                lease_bytes(v.leases.0.as_ref()) + lease_bytes(v.leases.1.as_ref()),
            );
            victims.push(v);
        }
    }
    victims
}

/// The idle lazy models other than `exclude`, in eviction order ([`rank`]): the recognition
/// models first, then the lowest class first (backfill, bulk, interactive, live), the least
/// recently used first within it.
pub(super) fn idle_lazy_in_order(entries: &Entries, exclude: Option<&ModelId>) -> Vec<ModelId> {
    let mut lazy: Vec<(usize, Instant, ModelId)> = entries
        .iter()
        .filter(|(k, e)| Some(*k) != exclude && is_idle_lazy(e))
        .map(|(k, e)| (rank(e), e.last_used, k.clone()))
        .collect();
    lazy.sort();
    lazy.into_iter().map(|(_, _, k)| k).collect()
}

/// A model's place in the eviction order, evicted first at 0. The recognition models (the members
/// of an exclusive group: the Whisper models, the live streaming model) yield first, owner ruling
/// 2026-12-21: every other model (search embeddings, rerankers, PII and redaction detectors,
/// alignment) ranks above all of them, so an idle recognition model gives way at once to any of
/// their loads and a recognition load never evicts one of them inside its hold. Within each tier
/// the class orders them ([`eviction_rank`]): the streaming model still outranks Whisper.
fn rank(e: &Entry) -> usize {
    let tier = if e.group.is_some() { 0 } else { 4 };
    tier + eviction_rank(e.class)
}

/// Evicted first at 0 within a tier: backfill, then bulk, interactive and live.
const fn eviction_rank(class: Class) -> usize {
    match class {
        Class::Backfill => 0,
        Class::Bulk => 1,
        Class::Interactive => 2,
        Class::Live => 3,
    }
}

/// Takes an idle model off the books: it is `Evicting` (a request for it waits) and holds its
/// leases until [`finish_unloads`] has freed it.
pub(super) fn take_for_unload(
    entries: &mut Entries,
    id: &ModelId,
    reason: Option<EvictReason>,
) -> Option<Unloading> {
    let e = entries.get_mut(id)?;
    e.state = ModelState::Evicting;
    Some(Unloading {
        id: id.clone(),
        reason,
        loader: Arc::clone(&e.loader),
        model: e.model.take(),
        leases: (e.weights.take(), e.workspace.take()),
    })
}

/// Unloads the models [`take_for_unload`] took, without the registry's lock: each adapter frees
/// its memory, its leases are given back, what the process still holds but no allocation uses is
/// given back to the device ([`crate::EvictingGovernor::release_unused`]), and it is `Absent`.
/// Logs one line per unload and counts each eviction by reason. Returns the ids unloaded.
/// Blocking.
pub(super) fn finish_unloads(shared: &Shared, victims: Vec<Unloading>) -> Vec<ModelId> {
    let mut ids = Vec::with_capacity(victims.len());
    for v in victims {
        let Unloading {
            id,
            reason,
            loader,
            model,
            leases,
        } = v;
        let lease_bytes = lease_bytes(leases.0.as_ref()) + lease_bytes(leases.1.as_ref());
        let started = shared.clock.now();
        if let Some(model) = model {
            loader.unload(model);
        }
        drop(leases);
        let released = shared.gov.release_unused();
        let mut entries = shared.lock();
        if let Some(e) = entries.get_mut(&id)
            && e.state == ModelState::Evicting
        {
            e.state = ModelState::Absent;
        }
        drop(entries);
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
            shared.gov.events().evicted(&id, reason);
        }
        shared.gov.events().model_loaded(&id, false);
        ids.push(id);
    }
    ids
}
