//! The batch-class cap of one model: the largest batch its batcher may form.
//!
//! Three things lower it, and all three share one [`ClassCap`] per model through the governor:
//! a refused workspace lease (the batcher, wave-2 plan section 3.2 rule 2), an OOM inside a unit
//! (the registry, rule 5) and an external allocator's overrun (the governor, section 5.3). It
//! only goes down during a process's life: a class that did not fit once is not retried on a
//! guess. Triton has no equivalent (its `max_batch_size` is static); halving is the smallest
//! rule that converges in log2(max_batch) steps.

use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};

/// A shared, shrink-only batch-size cap. Clones share the value.
#[derive(Debug, Clone)]
pub struct ClassCap(Arc<AtomicU32>);

impl Default for ClassCap {
    fn default() -> Self {
        Self(Arc::new(AtomicU32::new(u32::MAX)))
    }
}

impl ClassCap {
    /// The cap now (`u32::MAX` until something shrinks it).
    pub fn get(&self) -> u32 {
        self.0.load(Ordering::Acquire)
    }

    /// Lower the cap to half of `size` (at least 1) if that is below the cap now. Returns the
    /// cap after the call.
    pub fn shrink_below(&self, size: u32) -> u32 {
        let target = (size / 2).max(1);
        let before = self.0.fetch_min(target, Ordering::AcqRel);
        before.min(target)
    }
}
