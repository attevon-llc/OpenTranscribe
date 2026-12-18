//! The batch-class cap of one model: the largest batch its batcher may form.
//!
//! Three things lower it, and all three share one [`ClassCap`] per model through the governor:
//! a refused workspace lease (the batcher), an OOM inside a unit
//! (the registry, rule 5) and an external allocator's overrun (the governor, section 5.3).
//! Halving is the smallest rule that converges in log2(max_batch) steps. Triton has no equivalent
//! (its `max_batch_size` is static).
//!
//! It grows back: after `REGROW_AFTER` successful units in a row at the capped size the cap
//! doubles (review plan GS-R R3), so one tight moment (an idle model that has since gone, another
//! process's peak) does not cut the model's batch for the rest of the process. A cap that was
//! too high is found again by the next refusal, at the cost of one retried unit.

use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};

/// Successful units in a row at the capped size before the cap doubles.
pub(crate) const REGROW_AFTER: u32 = 32;

#[derive(Debug)]
struct Inner {
    cap: AtomicU32,
    /// Successful units at the capped size since the cap last moved.
    streak: AtomicU32,
}

/// A shared batch-size cap that halves on a refusal and doubles back after a run of successes.
/// Clones share the value.
#[derive(Debug, Clone)]
pub struct ClassCap(Arc<Inner>);

impl Default for ClassCap {
    fn default() -> Self {
        Self(Arc::new(Inner {
            cap: AtomicU32::new(u32::MAX),
            streak: AtomicU32::new(0),
        }))
    }
}

impl ClassCap {
    /// The cap now (`u32::MAX` until something shrinks it).
    pub fn get(&self) -> u32 {
        self.0.cap.load(Ordering::Acquire)
    }

    /// Lower the cap to half of `size` (at least 1) if that is below the cap now. Returns the
    /// cap after the call.
    pub fn shrink_below(&self, size: u32) -> u32 {
        let target = (size / 2).max(1);
        let before = self.0.cap.fetch_min(target, Ordering::AcqRel);
        self.0.streak.store(0, Ordering::Release);
        before.min(target)
    }

    /// A unit of `size` items succeeded. The [`REGROW_AFTER`]th success of a unit exactly at the
    /// cap since it last moved doubles it.
    pub(crate) fn note_success(&self, size: u32) {
        let cap = self.get();
        if cap == u32::MAX || size != cap {
            return;
        }
        if self.0.streak.fetch_add(1, Ordering::AcqRel) + 1 >= REGROW_AFTER {
            self.0.streak.store(0, Ordering::Release);
            // Lost to a concurrent shrink: the shrink wins, which is the safe answer.
            let grown = cap.saturating_mul(2);
            if self
                .0
                .cap
                .compare_exchange(cap, grown, Ordering::AcqRel, Ordering::Acquire)
                .is_ok()
            {
                tracing::info!(
                    cap = grown,
                    "a batch-class cap grows back after a run of successful units"
                );
            }
        }
    }
}
