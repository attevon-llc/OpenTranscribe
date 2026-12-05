//! Where the pipeline takes windows from: the [`AdmissionSource`] trait and [`WindowQueue`], a
//! bounded FIFO whose producers block when it is full.
//!
//! The engine supplies its own source over L1-C's `ClassQueue` (class priority, the backfill
//! share, round-robin over fairness keys), so ordering exists once in the engine; this crate
//! depends on no engine crate (WN-10). The queue here is the bench's and the standalone source.
//! It is a `Mutex` and two `Condvar`s, the standard library's bounded-buffer pattern
//! (`std::sync::Condvar` docs); `std::sync::mpsc::sync_channel` was not used because the
//! pipeline must count the waiting windows and take a batch without blocking.

use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::lane::LaneWindow;

/// One window of a job.
#[derive(Debug, Clone)]
pub struct JobWindow<T> {
    /// The job it belongs to.
    pub job: u64,
    /// Its index in the job, from 0; results come back in this order per job.
    pub index: u32,
    /// Whether it is the job's last window (its results then close the job).
    pub last: bool,
    /// The window.
    pub window: LaneWindow<T>,
}

/// Where a [`super::Transcriber`] takes windows from. Never blocks except in [`Self::wait`].
pub trait AdmissionSource<T> {
    /// Up to `max` windows, in the order they should start.
    fn take(&self, max: usize) -> Vec<JobWindow<T>>;
    /// Windows waiting.
    fn waiting(&self) -> usize;
    /// Whether no window will ever arrive again.
    fn is_closed(&self) -> bool;
    /// Waits at most `timeout` for a window to arrive or the source to close.
    fn wait(&self, timeout: Duration);
}

impl<T, S: AdmissionSource<T>> AdmissionSource<T> for Arc<S> {
    fn take(&self, max: usize) -> Vec<JobWindow<T>> {
        (**self).take(max)
    }
    fn waiting(&self) -> usize {
        (**self).waiting()
    }
    fn is_closed(&self) -> bool {
        (**self).is_closed()
    }
    fn wait(&self, timeout: Duration) {
        (**self).wait(timeout);
    }
}

/// Why a push did not queue its window; the window is handed back.
#[derive(Debug)]
pub enum PushError<T> {
    /// The queue stayed full for the whole timeout.
    Full(Box<JobWindow<T>>),
    /// The queue is closed.
    Closed(Box<JobWindow<T>>),
}

#[derive(Debug)]
struct State<T> {
    items: VecDeque<JobWindow<T>>,
    closed: bool,
}

/// A bounded FIFO of windows.
#[derive(Debug)]
pub struct WindowQueue<T> {
    capacity: usize,
    state: Mutex<State<T>>,
    not_full: Condvar,
    not_empty: Condvar,
}

impl<T> WindowQueue<T> {
    /// A queue that holds at most `capacity` windows (at least one).
    #[must_use]
    pub fn new(capacity: usize) -> Self {
        Self {
            capacity: capacity.max(1),
            state: Mutex::new(State {
                items: VecDeque::new(),
                closed: false,
            }),
            not_full: Condvar::new(),
            not_empty: Condvar::new(),
        }
    }

    fn lock(&self) -> MutexGuard<'_, State<T>> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Queues `window`, waiting at most `timeout` while the queue is full.
    ///
    /// # Errors
    ///
    /// [`PushError::Full`] after the timeout, [`PushError::Closed`] once the queue is closed.
    pub fn push_timeout(
        &self,
        window: JobWindow<T>,
        timeout: Duration,
    ) -> Result<(), PushError<T>> {
        let deadline = Instant::now() + timeout;
        let mut st = self.lock();
        loop {
            if st.closed {
                return Err(PushError::Closed(Box::new(window)));
            }
            if st.items.len() < self.capacity {
                st.items.push_back(window);
                drop(st);
                self.not_empty.notify_one();
                return Ok(());
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(PushError::Full(Box::new(window)));
            }
            st = self
                .not_full
                .wait_timeout(st, left)
                .unwrap_or_else(PoisonError::into_inner)
                .0;
        }
    }

    /// Ends the queue: pushes fail from now on; queued windows are still taken.
    pub fn close(&self) {
        self.lock().closed = true;
        self.not_empty.notify_all();
        self.not_full.notify_all();
    }
}

impl<T> AdmissionSource<T> for WindowQueue<T> {
    fn take(&self, max: usize) -> Vec<JobWindow<T>> {
        let mut st = self.lock();
        let n = max.min(st.items.len());
        let taken: Vec<_> = st.items.drain(..n).collect();
        drop(st);
        if !taken.is_empty() {
            self.not_full.notify_all();
        }
        taken
    }

    fn waiting(&self) -> usize {
        self.lock().items.len()
    }

    fn is_closed(&self) -> bool {
        self.lock().closed
    }

    fn wait(&self, timeout: Duration) {
        let st = self.lock();
        if st.items.is_empty() && !st.closed {
            drop(
                self.not_empty
                    .wait_timeout(st, timeout)
                    .unwrap_or_else(PoisonError::into_inner),
            );
        }
    }
}
