//! Exclusive groups ([`super::ModelRegistry::register_exclusive`]): models that do the same job,
//! of which the card holds one, such as every Whisper model the engine serves. The model a request
//! asks for is the one that stays: its idle siblings are given back before it loads, even when the
//! card has room for both, and again on each later request, so a sibling whose work was in flight
//! goes once that work is done and its hold has passed (no request is ever stopped, and two models
//! asked for in turn do not thrash). The idle reaper keeps the group's most recently used member,
//! the one the deployment chose; it is still lazy, so another model's load takes its room when it
//! needs it.

use std::time::Instant;

use super::{Entries, ModelState, Shared, policy};
use crate::governor::{EvictReason, ModelId};

/// The idle siblings of `id` past their hold, taken off the books to be unloaded.
pub(super) fn siblings_to_release(
    shared: &Shared,
    entries: &mut Entries,
    id: &ModelId,
    now: Instant,
) -> Vec<policy::Unloading> {
    let Some(group) = entries.get(id).and_then(|e| e.group) else {
        return Vec::new();
    };
    let idle: Vec<ModelId> = entries
        .iter()
        .filter(|(k, e)| {
            *k != id
                && e.group == Some(group)
                && policy::is_idle_lazy(e)
                && now.saturating_duration_since(e.last_used) >= policy::hold(shared, e)
        })
        .map(|(k, _)| k.clone())
        .collect();
    idle.iter()
        .filter_map(|k| policy::take_for_unload(entries, k, Some(EvictReason::Room)))
        .collect()
}

/// Whether `id` is the most recently used member of its group on the card, which the idle reaper
/// keeps. A member that is not on the card (never loaded, or given back) does not count.
pub(super) fn is_resident_member(entries: &Entries, id: &ModelId) -> bool {
    let Some(e) = entries.get(id) else {
        return false;
    };
    let Some(group) = e.group else {
        return false;
    };
    entries
        .iter()
        .filter(|(k, other)| {
            *k != id && other.group == Some(group) && other.state != ModelState::Absent
        })
        .all(|(_, other)| other.last_used <= e.last_used)
}
