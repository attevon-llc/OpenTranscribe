//! CPU-only rig for `--dry-run`: sleeps instead of launching kernels, so the harness, the output
//! lines and the decision rule can be exercised on a machine with no GPU.

use std::time::Duration;

use spike_common::Result;

use crate::harness::Rig;

/// Sleeping stand-in for the GPU.
pub struct FakeRig {
    /// Pretend heavy kernel time.
    pub heavy_ms: u32,
    /// Kernels per heavy batch.
    pub batch: u32,
}

impl Rig for FakeRig {
    fn heavy_batch(&self) -> Result<u32> {
        std::thread::sleep(Duration::from_millis(u64::from(self.heavy_ms * self.batch)));
        Ok(self.batch)
    }

    fn chain(&self) -> Result<()> {
        std::thread::sleep(Duration::from_millis(1));
        Ok(())
    }
}
