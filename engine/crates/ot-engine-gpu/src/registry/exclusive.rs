//! Exclusive groups ([`super::ModelRegistry::register_exclusive`]): models that do the same job,
//! of which the card holds one, such as every Whisper model the engine serves. The model a request
//! asks for is the one that stays: its idle siblings are given back before it loads, even when the
//! card has room for both, and again on each later request, so a sibling whose work was in flight
//! goes once that work is done and its hold has passed (no request is ever stopped, and two models
//! asked for in turn do not thrash).
//!
//! What stays on the card when idle is the group's [`Keep`] (owner ruling 2026-12-21: only the
//! chosen offline model stays resident when idle):
//!
//! - [`Keep::Chosen`] (the Whisper models): the idle reaper keeps the group's **kept member**, the
//!   member the deployment chose ([`super::ModelRegistry::keep`]) while it is on the card (another
//!   member a request asked for is given back when idle), or with none chosen the most recently
//!   used member on the card. It is still lazy: another model's load takes its room
//!   when it needs it, except a [`Keep::WhileUsed`] one.
//! - [`Keep::WhileUsed`] (the live streaming models): loaded only while something uses it, and
//!   only into room beside every kept member (owner ruling 2026-12-21: the streaming model is
//!   used only if there is room beside the chosen offline model). It never evicts a kept member,
//!   and [`super::ModelRegistry::has_room`] counts neither a kept member's room as free nor the
//!   room the chosen member needs while it is off the card. The idle reaper gives it back like
//!   any lazy model.
//! - [`Keep::Idle`] (the Parakeet models): given back by the idle reaper like any lazy model.

use std::time::Instant;

use super::{Entries, Entry, ModelRegistry, ModelState, Shared, policy};
use crate::governor::{EvictReason, ModelId};

/// What of an exclusive group stays on the card when idle (module docs).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Keep {
    /// The deployment's chosen model: the idle reaper keeps the group's kept member, and a
    /// [`Keep::WhileUsed`] model never takes its room.
    Chosen,
    /// Loaded only while something uses it, into room beside every kept member.
    WhileUsed,
    /// Given back when idle like any lazy model.
    Idle,
}

/// An exclusive group: its name and what of it stays on the card ([`Keep`]).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Group {
    name: &'static str,
    keep: Keep,
}

impl Group {
    /// The group `name`, kept as `keep` says.
    #[must_use]
    pub const fn new(name: &'static str, keep: Keep) -> Self {
        Self { name, keep }
    }

    /// The group's name.
    #[must_use]
    pub const fn name(self) -> &'static str {
        self.name
    }

    /// What of the group stays on the card.
    #[must_use]
    pub const fn keep(self) -> Keep {
        self.keep
    }
}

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

/// The kept member of `group` (module docs): the chosen member when the deployment named one, and
/// only while it is on the card (another member a request asked for is given back when idle);
/// with none named, the most recently used member on the card.
fn kept_member(entries: &Entries, group: Group) -> Option<&ModelId> {
    let members = || entries.iter().filter(move |(_, e)| e.group == Some(group));
    match members().find(|(_, e)| e.chosen) {
        Some((k, e)) => (e.state != ModelState::Absent).then_some(k),
        None => members()
            .filter(|(_, e)| e.state != ModelState::Absent)
            .max_by_key(|(_, e)| e.last_used)
            .map(|(k, _)| k),
    }
}

/// Whether `id` is the kept member of a [`Keep::Chosen`] group: the model the idle reaper leaves on
/// the card and a [`Keep::WhileUsed`] load never evicts.
pub(super) fn is_kept(entries: &Entries, id: &ModelId) -> bool {
    entries
        .get(id)
        .and_then(|e| e.group)
        .is_some_and(|g| g.keep == Keep::Chosen && kept_member(entries, g) == Some(id))
}

impl ModelRegistry {
    /// Names `id` the deployment's chosen member of its [`Keep::Chosen`] group: the member the idle
    /// reaper keeps, and the one whose room a [`Keep::WhileUsed`] model leaves free. Returns
    /// whether `id` is a member of such a group; nothing changes otherwise.
    pub fn keep(&self, id: &ModelId) -> bool {
        let mut entries = self.0.lock();
        let Some(group) = entries
            .get(id)
            .and_then(|e| e.group)
            .filter(|g| g.keep == Keep::Chosen)
        else {
            return false;
        };
        for (k, e) in entries.iter_mut() {
            if e.group == Some(group) {
                e.chosen = k == id;
            }
        }
        true
    }
}

/// Whether the waiter `waiter` must leave `k` alone because `k` is a kept member and `waiter` is
/// a [`Keep::WhileUsed`] model (module docs).
pub(super) fn shielded(entries: &Entries, waiter: Option<&Entry>, k: &ModelId) -> bool {
    waiter
        .and_then(|w| w.group)
        .is_some_and(|g| g.keep == Keep::WhileUsed)
        && is_kept(entries, k)
}

/// The room `waiter` must leave free for the chosen members that are off the card: for a
/// [`Keep::WhileUsed`] waiter, the smallest load of each [`Keep::Chosen`] group's chosen member
/// that is not on the card; 0 for any other waiter. A sibling on the card in its place is not
/// subtracted: it is not kept, so its room is what the waiter may take.
pub(super) fn set_aside(entries: &Entries, waiter: &Entry) -> u64 {
    if waiter.group.is_none_or(|g| g.keep != Keep::WhileUsed) {
        return 0;
    }
    entries
        .values()
        .filter(|e| {
            e.chosen
                && e.state == ModelState::Absent
                && e.group.is_some_and(|g| g.keep == Keep::Chosen)
        })
        .map(policy::least_need)
        .fold(0, u64::saturating_add)
}
