//! The seam between the backend and scriptrs: a scheduler that turns one slice of audio into
//! tokens. The real one is `scriptrs_glue` (feature `parakeet`); every
//! test of the rotation, the executor and the registry runs on a fake.

use std::num::NonZeroU32;
use std::sync::Arc;

use ot_engine_gpu::{Lease, LoadError};

use crate::parakeet::words::Token;

/// Why a slice did not come back as tokens.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum SliceError {
    /// A device allocation failed; the registry shrinks the batch class and retries once.
    #[error("out of device memory: {0}")]
    Oom(String),
    /// Anything else: a kernel launch, a bad weight file, a stopped scheduler.
    #[error("{0}")]
    Failed(String),
}

/// A slice that was submitted. Dropping it without waiting cancels the windows that have not
/// started on the device.
pub trait PendingSlice: Send {
    /// Blocks until every window of the slice has run, then returns its tokens in slice time.
    ///
    /// # Errors
    ///
    /// [`SliceError`] when a window or the batch it shared failed.
    fn wait(self: Box<Self>) -> Result<Vec<Token>, SliceError>;
}

/// scriptrs' scheduler as the backend uses it: one per loaded model, shared by every job.
pub trait SliceScheduler: Send + Sync {
    /// Queues `audio` (mono 16 kHz samples), waiting while the scheduler holds its
    /// `max_requests`; the backend keeps its in-flight slices below that, so it does not wait.
    /// An `urgent` slice (a live window) is served ahead of every slice that is not: it waits
    /// for the encoder batch on the device, not for the batch slices queued before it (scriptrs'
    /// `submit_urgent`, patch U18).
    ///
    /// # Errors
    ///
    /// [`SliceError`] when the audio is refused (empty, not finite) or the scheduler stopped.
    fn submit(&self, audio: Arc<[f32]>, urgent: bool) -> Result<Box<dyn PendingSlice>, SliceError>;

    /// Caps the 30 s windows one encoder launch of slices that are not urgent may hold, from the
    /// next launch on; `None` lifts the cap. An urgent window waits for the launch on the device,
    /// so while a live session is open a one-window launch is the longest it waits behind batch
    /// work (scriptrs' `set_backlog_batch_limit`, patch U20). With no cap the scheduler makes the
    /// choices it makes without this call.
    fn cap_batch_launch(&self, windows: Option<NonZeroU32>);
}

/// Builds a model's scheduler when the registry loads it.
pub trait SchedulerFactory: Send + Sync {
    /// Loads the weights and starts the scheduler. Blocking; called by the registry on a model
    /// runner thread. `weights` is the governor lease covering the weights.
    ///
    /// # Errors
    ///
    /// [`LoadError::OutOfMemory`] when the allocator ran out; [`LoadError::Failed`] for missing or
    /// wrong files.
    fn start(&self, weights: &Lease) -> Result<Arc<dyn SliceScheduler>, LoadError>;
}
