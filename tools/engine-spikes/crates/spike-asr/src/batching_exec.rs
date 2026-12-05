//! Executors for the S14 sweep: the scriptrs scheduler and CT2 `generate`, each running a batch of
//! identical 30 s windows to completion.

use std::sync::Arc;

use scriptrs::TranscriptionScheduler;
use spike_asr_common::batching::Executor;

type BoxError = Box<dyn std::error::Error + Send + Sync>;

/// A batch of `n` windows submitted together to the scheduler, whose own `max_batch` and
/// `decoder_rows` (set when it was built) decide how they are grouped on the device.
pub struct SchedulerExec<'a> {
    /// The scheduler under test.
    pub scheduler: &'a TranscriptionScheduler,
    /// The 30 s window every request carries.
    pub window: Arc<[f32]>,
}

impl Executor for SchedulerExec<'_> {
    fn run_batch(&self, n: usize) -> Result<(), BoxError> {
        let pending: Result<Vec<_>, _> = (0..n)
            .map(|_| self.scheduler.submit(Arc::clone(&self.window)))
            .collect();
        for p in pending? {
            p.wait()?;
        }
        Ok(())
    }
}

/// A CT2 `generate` call over `n` copies of one mel window.
#[cfg(feature = "ct2")]
pub struct Ct2Exec<'a> {
    /// The loaded model.
    pub model: &'a crate::whisper_ct2::Ct2Whisper,
    /// One `n_mels x 3000` feature window.
    pub window: Vec<f32>,
}

#[cfg(feature = "ct2")]
impl Executor for Ct2Exec<'_> {
    fn run_batch(&self, n: usize) -> Result<(), BoxError> {
        Ok(self.model.generate_burst(&self.window, n, "en")?)
    }
}
