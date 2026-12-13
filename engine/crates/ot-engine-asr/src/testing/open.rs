//! The [`FakeBackend`](super::FakeBackend)'s open job: each `add` is one batch on the worker,
//! as `submit` queues one, so a job handed over while it is planned gets every window answered
//! as one submission of them all would. A job dropped unsealed is abandoned: its windows still
//! queued fail as cancelled, and the backend counts it.

use std::sync::Arc;
use std::sync::atomic::Ordering;

use tokio_util::sync::CancellationToken;

use super::{Batch, Queue};
use crate::backend::{OpenJob, WindowSink};
use crate::error::AsrError;
use crate::types::WindowSpec;

pub(super) struct FakeOpenJob {
    queue: Arc<Queue>,
    sink: WindowSink,
    /// A child of the job's cancellation, cancelled when the job is abandoned.
    cancel: CancellationToken,
    next: u32,
    sealed: bool,
}

impl FakeOpenJob {
    pub(super) fn new(queue: Arc<Queue>, sink: WindowSink, cancel: CancellationToken) -> Self {
        Self {
            queue,
            sink,
            cancel,
            next: 0,
            sealed: false,
        }
    }
}

impl OpenJob for FakeOpenJob {
    fn add(&mut self, windows: Vec<WindowSpec>) -> Result<(), AsrError> {
        if self.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        if windows.is_empty() {
            return Ok(());
        }
        let in_order = windows
            .iter()
            .zip(self.next..)
            .all(|(w, want)| w.index == want);
        if !in_order {
            return Err(AsrError::Unsupported(format!(
                "an open job's windows come in order: expected window {}",
                self.next
            )));
        }
        let n = u32::try_from(windows.len()).unwrap_or(u32::MAX);
        self.queue.enqueue(Batch {
            windows,
            sink: self.sink.clone(),
            cancel: self.cancel.clone(),
            alignatt: None,
        })?;
        self.next += n;
        Ok(())
    }

    fn seal(mut self: Box<Self>, windows: Vec<WindowSpec>) -> Result<(), AsrError> {
        self.add(windows)?;
        self.sealed = true;
        Ok(())
    }
}

impl Drop for FakeOpenJob {
    fn drop(&mut self) {
        if !self.sealed {
            self.cancel.cancel();
            self.queue.abandoned.fetch_add(1, Ordering::AcqRel);
        }
    }
}
