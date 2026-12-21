//! A model loaded only while something uses it (the live streaming model): whether it has room on
//! the card now, so the live engine offers its slots only then, and its release when its last user
//! ends instead of after the idle limit.

use super::{ModelRegistry, ModelState, exclusive, policy};
use crate::governor::{EvictReason, ModelId};

impl ModelRegistry {
    /// Whether `id` is a lazy model on the card with no queued or running work: what the next
    /// load may evict, and what [`Self::release_if_idle`] gives back.
    pub fn is_idle(&self, id: &ModelId) -> bool {
        self.0.lock().get(id).is_some_and(policy::is_idle_lazy)
    }

    /// Whether `id` has room on the card now: it is on the card or loading, or the free room and
    /// what the idle models that give way to it hold would take its smallest load, so it loads
    /// without waiting for work in flight to end. An unregistered id is not refused. What the
    /// live engine offers a streaming slot on: without room, live captions run on the offline
    /// model instead of waiting for a file to finish.
    ///
    /// For a model loaded only while used ([`super::Keep::WhileUsed`], the streaming model) the
    /// room is the room beside the chosen offline model: the kept Whisper member's room is not
    /// counted as free, and while the chosen member is off the card its smallest load is set
    /// aside, so a live session never takes the room file transcription needs.
    pub fn has_room(&self, id: &ModelId) -> bool {
        let shared = &self.0;
        let now = shared.clock.now();
        let entries = shared.lock();
        let Some(e) = entries.get(id) else {
            return true;
        };
        if e.state != ModelState::Absent {
            return true;
        }
        let reclaimable = policy::reclaimable(shared, &entries, id, false, now);
        shared
            .gov
            .available_bytes()
            .saturating_add(reclaimable)
            .saturating_sub(exclusive::set_aside(&entries, e))
            >= policy::least_need(e)
    }

    /// Gives `id` back now when it is a lazy model on the card with no queued or running work,
    /// whatever its hold: for a model that is loaded only while something uses it (the live
    /// streaming model, given back when its last session ends). Returns whether it was unloaded.
    /// Blocking: the adapter frees its memory on the calling thread.
    pub fn release_if_idle(&self, id: &ModelId) -> bool {
        let shared = &self.0;
        let mut entries = shared.lock();
        let idle = entries.get(id).is_some_and(policy::is_idle_lazy);
        let unloading = idle
            .then(|| policy::take_for_unload(&mut entries, id, Some(EvictReason::Idle)))
            .flatten();
        drop(entries);
        !policy::finish_unloads(shared, unloading.into_iter().collect()).is_empty()
    }
}
