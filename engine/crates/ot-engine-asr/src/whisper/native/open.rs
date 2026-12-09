//! The jobs with windows in the executor's [`Reorder`], so a job that ends without its last
//! window (cancelled, or dropped by every holder) is let go of: its held windows here, and its
//! timeline on the delivery thread. Without this, the reorder entry and the timeline of every
//! cancelled long job stayed for the life of the process (its last window never arrives: the feed
//! drops a cancelled job's backlog).

use std::collections::BTreeMap;
use std::sync::{Arc, Weak};

use ot_whisper::pipeline::Reorder;

use super::exec::{JobPlan, Tag};

/// Jobs that have had a window pushed into the reorder buffer and are still held there.
#[derive(Debug, Default)]
pub(super) struct OpenJobs {
    jobs: BTreeMap<u64, Weak<JobPlan>>,
}

impl OpenJobs {
    /// Notes that a window of `job` entered the reorder buffer.
    pub(super) fn note(&mut self, job: &Arc<JobPlan>) {
        self.jobs
            .entry(job.id)
            .or_insert_with(|| Arc::downgrade(job));
    }

    /// The jobs that ended without their last window, each forgotten by `reorder` and returned
    /// once. A job `reorder` no longer holds (its last window is out) is let go of as well.
    pub(super) fn ended(&mut self, reorder: &mut Reorder<Tag>) -> Vec<u64> {
        let mut ended = Vec::new();
        self.jobs.retain(|&id, job| {
            if job.upgrade().is_none_or(|j| j.cancel.is_cancelled()) {
                reorder.forget(id);
                ended.push(id);
                return false;
            }
            reorder.holds(id)
        });
        ended
    }

    /// Jobs noted and not yet let go of.
    #[cfg(test)]
    pub(super) fn len(&self) -> usize {
        self.jobs.len()
    }
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, Instant};

    use ot_engine_core::Class;
    use ot_whisper::lane::LaneError;
    use ot_whisper::pipeline::Delivered;

    use super::*;
    use crate::whisper::native::feed::tests::job_with_stream;

    fn push(reorder: &mut Reorder<Tag>, open: &mut OpenJobs, job: &Arc<JobPlan>, index: u32) {
        open.note(job);
        let tag = Tag {
            job: Arc::clone(job),
            index,
            admitted: Instant::now(),
            queued: Duration::ZERO,
            h2d_bytes: 0,
        };
        let last = index == job.last_index();
        reorder.push(
            Delivered {
                job: job.id,
                index,
                tag,
                result: Err(LaneError::StepBound(0)),
                alignment: None,
                capture: None,
            },
            last,
        );
    }

    #[test]
    fn a_job_cancelled_before_its_last_window_is_let_go_of_once() {
        let (mut reorder, mut open) = (Reorder::default(), OpenJobs::default());
        let (job, _, _stream) = job_with_stream(1, Class::Bulk, 5);
        push(&mut reorder, &mut open, &job, 0);
        push(&mut reorder, &mut open, &job, 2);
        assert_eq!(reorder.drain().len(), 1);
        assert!(open.ended(&mut reorder).is_empty(), "still running");
        assert_eq!(reorder.open_jobs(), 1);
        job.cancel.cancel();
        assert_eq!(open.ended(&mut reorder), [1]);
        assert_eq!((reorder.open_jobs(), open.len()), (0, 0));
        assert!(open.ended(&mut reorder).is_empty(), "told once");
    }

    #[test]
    fn a_finished_job_is_let_go_of_without_being_ended() {
        let (mut reorder, mut open) = (Reorder::default(), OpenJobs::default());
        let (job, _, _stream) = job_with_stream(2, Class::Bulk, 2);
        push(&mut reorder, &mut open, &job, 0);
        push(&mut reorder, &mut open, &job, 1);
        assert_eq!(reorder.drain().len(), 2);
        assert!(open.ended(&mut reorder).is_empty());
        assert_eq!(open.len(), 0);
    }

    #[test]
    fn a_job_nobody_holds_any_more_is_ended() {
        let (mut reorder, mut open) = (Reorder::default(), OpenJobs::default());
        let (job, work, stream) = job_with_stream(3, Class::Bulk, 3);
        push(&mut reorder, &mut open, &job, 1);
        // The held window's tag keeps the plan alive until the buffer forgets it; with only the
        // buffer holding it, the job is still open.
        drop((work, stream));
        assert!(open.ended(&mut reorder).is_empty());
        reorder.forget(3);
        drop(job);
        assert_eq!(open.ended(&mut reorder), [3]);
    }
}
