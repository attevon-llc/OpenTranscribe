//! Time for the registry and the batchers, behind a trait so their policy is tested on a manual
//! clock (wave-2 plan section 5.4) instead of with sleeps.

use std::fmt;
use std::time::Instant;

/// Where the registry and the batchers read the time.
pub trait Clock: Send + Sync + fmt::Debug {
    /// The time now.
    fn now(&self) -> Instant;
}

/// The monotonic system clock.
#[derive(Debug, Clone, Copy, Default)]
pub struct SystemClock;

impl Clock for SystemClock {
    fn now(&self) -> Instant {
        Instant::now()
    }
}
