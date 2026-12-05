//! Test doubles for the traits that reach a real card. Compiled for tests and under the
//! `test-support` feature only; nothing in a production path constructs them.

use std::sync::atomic::{AtomicU64, Ordering};

use crate::{GpuError, VramProbe};

/// A [`VramProbe`] whose free memory the test sets.
#[derive(Debug)]
pub struct FakeProbe {
    free: AtomicU64,
    total: u64,
}

impl FakeProbe {
    /// A device of `total` bytes with `free` bytes free.
    pub fn new(free: u64, total: u64) -> Self {
        Self {
            free: AtomicU64::new(free),
            total,
        }
    }

    /// Change what the device reports free, as another process would.
    pub fn set_free(&self, free: u64) {
        self.free.store(free, Ordering::SeqCst);
    }
}

impl VramProbe for FakeProbe {
    fn mem_info(&self) -> Result<(u64, u64), GpuError> {
        Ok((self.free.load(Ordering::SeqCst), self.total))
    }
}
