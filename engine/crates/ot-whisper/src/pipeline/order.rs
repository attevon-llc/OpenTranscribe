//! Results back in window order per job (Triton's
//! `preserve_ordering`, kept per job rather than across jobs).

use std::collections::BTreeMap;

use crate::align::{AlignMatrix, HeadAttention};
use crate::lane::LaneError;
use crate::reference::search::WindowResult;

/// One window's result, delivered in its job's order.
#[derive(Debug)]
pub struct Delivered<T> {
    /// The job.
    pub job: u64,
    /// The window's index in the job.
    pub index: u32,
    /// The caller's tag.
    pub tag: T,
    /// Its hypotheses, or why this window failed.
    pub result: Result<WindowResult, LaneError>,
    /// The best hypothesis's alignment matrix, when the window asked for one.
    pub alignment: Option<AlignMatrix>,
    /// What the row captured while it decoded, when the window asked for it.
    pub capture: Option<HeadAttention>,
}

#[derive(Debug)]
struct Job<T> {
    next: u32,
    last: Option<u32>,
    held: BTreeMap<u32, Delivered<T>>,
}

/// Holds results that finished ahead of an earlier window of the same job.
#[derive(Debug)]
pub struct Reorder<T> {
    jobs: BTreeMap<u64, Job<T>>,
}

impl<T> Default for Reorder<T> {
    fn default() -> Self {
        Self {
            jobs: BTreeMap::new(),
        }
    }
}

impl<T> Reorder<T> {
    /// Takes a finished window; `last` marks its job's final window.
    pub fn push(&mut self, done: Delivered<T>, last: bool) {
        let job = self.jobs.entry(done.job).or_insert_with(|| Job {
            next: 0,
            last: None,
            held: BTreeMap::new(),
        });
        if last {
            job.last = Some(done.index);
        }
        job.held.insert(done.index, done);
    }

    /// Every result whose earlier windows have all been delivered, by job id, each job in window
    /// order. A job is forgotten once its last window is out.
    pub fn drain(&mut self) -> Vec<Delivered<T>> {
        let mut out = Vec::new();
        self.jobs.retain(|_, job| {
            while let Some(done) = job.held.remove(&job.next) {
                out.push(done);
                job.next += 1;
            }
            job.last.is_none_or(|last| job.next <= last)
        });
        out
    }

    /// Jobs with windows still outstanding.
    #[must_use]
    pub fn open_jobs(&self) -> usize {
        self.jobs.len()
    }

    /// Whether `job` has windows still outstanding.
    #[must_use]
    pub fn holds(&self, job: u64) -> bool {
        self.jobs.contains_key(&job)
    }

    /// Drops `job` and the results it holds: it ended without its last window (it was
    /// cancelled), which would otherwise keep it here for good.
    pub fn forget(&mut self, job: u64) {
        self.jobs.remove(&job);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn done(job: u64, index: u32) -> Delivered<()> {
        Delivered {
            job,
            index,
            tag: (),
            result: Err(LaneError::StepBound(0)),
            alignment: None,
            capture: None,
        }
    }

    #[test]
    fn results_leave_in_window_order_per_job_and_a_finished_job_is_forgotten() {
        let mut order = Reorder::default();
        order.push(done(1, 1), false);
        order.push(done(2, 0), true);
        let out: Vec<_> = order.drain().iter().map(|d| (d.job, d.index)).collect();
        assert_eq!(out, [(2, 0)]);
        order.push(done(1, 2), true);
        assert!(order.drain().is_empty());
        order.push(done(1, 0), false);
        let out: Vec<_> = order.drain().iter().map(|d| (d.job, d.index)).collect();
        assert_eq!(out, [(1, 0), (1, 1), (1, 2)]);
        assert_eq!(order.open_jobs(), 0);
    }

    #[test]
    fn a_forgotten_job_holds_nothing() {
        let mut order = Reorder::default();
        order.push(done(1, 0), false);
        order.push(done(1, 2), false);
        order.push(done(2, 1), true);
        assert_eq!(order.drain().len(), 1);
        assert!(order.holds(1));
        order.forget(1);
        assert!(!order.holds(1));
        assert_eq!(order.open_jobs(), 1, "only job 2 is left");
        order.push(done(2, 0), false);
        assert_eq!(order.drain().len(), 2);
        assert_eq!(order.open_jobs(), 0);
    }
}
