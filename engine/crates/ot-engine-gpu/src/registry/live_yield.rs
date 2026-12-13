//! The registry's side of live admission ([`crate::sched`]'s `yielding` module): batch work on
//! the card gives way to a live session beyond the live reserve, never by stopping a unit that
//! runs.

use super::{ModelRegistry, policy};
use crate::governor::{EvictReason, ModelId};
use crate::sched::BatchYield;

impl BatchYield for ModelRegistry {
    fn evict_idle(&self, bytes: u64) -> Vec<ModelId> {
        let shared = &self.0;
        let room = shared.gov.room(bytes);
        // What is committed beyond the budget now (the NVML sampler can shrink it under the
        // leases) has to come back too before `bytes` fit.
        let over = room
            .leased_bytes
            .saturating_add(room.live_reserved_bytes)
            .saturating_sub(room.effective_bytes);
        // Live outranks every batch class, so no minimum residency holds against it (`waived`).
        let unloading = policy::evict(
            shared,
            &mut shared.lock(),
            (bytes.saturating_add(over), EvictReason::Room),
            None,
            true,
        );
        policy::finish_unloads(shared, unloading)
    }

    fn shrink_batch(&self) -> Vec<(ModelId, u32)> {
        self.0
            .lock()
            .iter()
            .filter(|(_, e)| e.work > 0 && e.unit_class > 1)
            .map(|(id, e)| {
                let cap = self.0.gov.class_cap(id).shrink_below(e.unit_class);
                tracing::info!(model = %id, unit = e.unit_class, cap, "a batch cap halves for a live session");
                (id.clone(), cap)
            })
            .collect()
    }
}
