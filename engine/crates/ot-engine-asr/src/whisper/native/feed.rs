//! The feed from jobs into the runner's batcher: a job's windows enter the batcher's bounded
//! class queue as room frees, never more than it holds.
//!
//! A job submits every window at once (its word timing runs across them in order), and a long
//! file has more windows than a class queue holds (`max_queue_size`). Refusing it would refuse
//! every long file. So the windows wait in the job's backlog, jobs wait in submission order, and
//! [`Feed::pump`] moves windows into the batcher until it refuses one. The submitter pumps once;
//! the executor pumps after every batch it takes, which is exactly when room appears. The
//! batcher stays the one place where classes and fairness decide what runs next.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError};

use ot_engine_core::AudioSeconds;
use ot_engine_gpu::batcher::Submission;
use ot_engine_gpu::runner::{RunnerHandle, SubmitError};

use super::exec::{JobPlan, Kind, Work};

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Jobs whose windows have not all entered the batcher, oldest first.
#[derive(Default)]
pub struct Feed {
    handle: OnceLock<RunnerHandle<Work, Kind>>,
    waiting: Mutex<VecDeque<Arc<JobPlan>>>,
}

impl std::fmt::Debug for Feed {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Feed")
            .field("waiting", &lock(&self.waiting).len())
            .finish_non_exhaustive()
    }
}

impl Feed {
    /// Connects the feed to the runner it fills; later calls are ignored.
    pub fn attach(&self, handle: RunnerHandle<Work, Kind>) {
        let _ = self.handle.set(handle);
    }

    /// Queues `windows` (the job's, in index order) behind every job already waiting, and
    /// moves what fits into the batcher.
    pub fn submit(&self, job: &Arc<JobPlan>, windows: Vec<Work>) {
        lock(&job.backlog).extend(windows);
        lock(&self.waiting).push_back(Arc::clone(job));
        self.pump();
    }

    /// Moves waiting windows into the batcher, oldest job first, until it refuses one. A
    /// cancelled job's windows are dropped; when the runner has stopped, every waiting window is
    /// dropped, and each job's stream ends short (its caller reports the missing windows).
    pub fn pump(&self) {
        let Some(handle) = self.handle.get() else {
            return;
        };
        let mut waiting = lock(&self.waiting);
        while let Some(job) = waiting.front().cloned() {
            let mut backlog = lock(&job.backlog);
            if job.cancel.is_cancelled() {
                backlog.clear();
            }
            while let Some(work) = backlog.pop_front() {
                let cost = match &work {
                    Work::Window { index, .. } => {
                        job.windows.get(*index as usize).map_or(0.0, |w| w.1)
                    }
                    Work::Detect { .. } => 0.0,
                };
                let submission = Submission {
                    class: job.class,
                    fairness: job.fairness,
                    cost: AudioSeconds(cost),
                    key: Kind::Transcribe,
                    item: work,
                };
                match handle.submit(submission) {
                    Ok(()) => {}
                    Err(SubmitError::Busy(busy)) => {
                        backlog.push_front(busy.item);
                        return;
                    }
                    Err(SubmitError::Closed(_)) => {
                        backlog.clear();
                        drop(backlog);
                        for j in waiting.drain(..) {
                            lock(&j.backlog).clear();
                        }
                        return;
                    }
                }
            }
            drop(backlog);
            waiting.pop_front();
        }
    }
}
