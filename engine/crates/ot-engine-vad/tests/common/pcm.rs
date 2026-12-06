//! An in-memory PCM whose readable length the test moves.

use std::ops::Range;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

use ot_engine_audio::spool::{PcmError, PcmRead, check_range};

/// In-memory PCM whose readable length the test moves.
pub(crate) struct GrowingPcm {
    pub samples: Vec<f32>,
    pub watermark: AtomicU64,
    pub complete: AtomicBool,
}

impl GrowingPcm {
    pub(crate) fn new(samples: Vec<f32>) -> Self {
        Self {
            samples,
            watermark: AtomicU64::new(0),
            complete: AtomicBool::new(false),
        }
    }

    pub(crate) fn grow_to(&self, n: u64, complete: bool) {
        self.watermark.store(n, Ordering::Release);
        self.complete.store(complete, Ordering::Release);
    }
}

impl PcmRead for GrowingPcm {
    fn watermark(&self) -> u64 {
        self.watermark.load(Ordering::Acquire)
    }

    fn is_complete(&self) -> bool {
        self.complete.load(Ordering::Acquire)
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        check_range(&range, out.len(), self.watermark())?;
        let start = usize::try_from(range.start).unwrap_or(usize::MAX);
        out.copy_from_slice(&self.samples[start..start + out.len()]);
        Ok(())
    }

    fn read_s16(&self, _range: Range<u64>, _out: &mut [i16]) -> Result<(), PcmError> {
        Err(PcmError::Io(std::io::Error::other("not used by the scan")))
    }
}
