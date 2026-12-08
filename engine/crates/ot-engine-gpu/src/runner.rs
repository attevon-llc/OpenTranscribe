//! `ModelRunner`: one OS thread per model that turns its batcher's batches into executor calls
//! (wave-2 plan section 5.3).
//!
//! - **One thread per model.** Model execution blocks (CTranslate2 and the CUDA driver are
//!   synchronous), so it never runs on a tokio worker; one thread per model also gives one
//!   ordered stream of units per model, like Triton's one instance per model
//!   (`docs/user_guide/model_configuration.md`, "Instance Groups": concurrency comes from
//!   batching, not from instances).
//! - **Bounded input.** Producers call [`RunnerHandle::submit`] from any thread; it never blocks
//!   and returns [`SubmitError::Busy`] with a retry hint when the item's class is full. The
//!   batcher's [`ot_engine_core::ClassQueue`] is the bounded channel: a second channel in front
//!   of it would only add a second bound and a second place to lose items at shutdown. A
//!   `Condvar` wakes the thread; every wait has a timeout.
//! - **The gate.** [`Gate`] has a flag, `live_open`, which the live-open cap of
//!   [`crate::sched`] sets while a session is open; while it is set the batcher caps a batch at
//!   `live_open_max_batch`, scaled by the gate's [`LiveShare`] when the live control loop runs.
//!   Both are read when a batch is formed, so a batch already dispatched is never touched.
//! - **Graceful shutdown.** [`ModelRunner::shutdown`] refuses new items, runs everything queued
//!   (ignoring the delay), and waits for the thread with a timeout; a runner that does not stop
//!   in time is reported, never killed.
//!
//! A panicking executor loses its batch (its items' reply channels close, which their owners
//! see as a failure) but does not stop the runner.
//!
//! **Continuous batching** ([`ModelRunner::spawn_continuous`]). A decode lane keeps windows in
//! flight across many calls: a finished window frees its rows and the next queued window takes
//! them while the others keep decoding (row refill), so windows of different jobs share the
//! model's one lane. Such an executor implements [`Continuous`]: the runner caps each batch at
//! the executor's free room, admits it, and steps the executor between polls instead of
//! sleeping while work is in flight. The executor is built on the runner thread by the setup
//! closure (its device state may borrow what that closure built there) and driven through a
//! [`Driver`].

use std::hash::Hash;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use crate::batcher::{Batch, BatcherCore, Busy, LiveShare, Poll, Submission};
use crate::clock::Clock;
use crate::governor::ModelId;

/// The longest the thread sleeps without looking at its batcher again.
const MAX_IDLE_WAIT: Duration = Duration::from_secs(1);

/// Flags the runner reads before each dispatch.
#[derive(Debug)]
pub struct Gate {
    live_open: AtomicBool,
    live_share: AtomicU32,
}

impl Default for Gate {
    fn default() -> Self {
        Self {
            live_open: AtomicBool::new(false),
            live_share: AtomicU32::new(LiveShare::FULL.permille()),
        }
    }
}

impl Gate {
    /// Whether a live session is open (batches are capped at `live_open_max_batch`).
    pub fn live_open(&self) -> bool {
        self.live_open.load(Ordering::Acquire)
    }

    /// Open or close the live gate (L4-A).
    pub fn set_live_open(&self, open: bool) {
        self.live_open.store(open, Ordering::Release);
    }

    /// The part of `live_open_max_batch` a batch may use while the gate is open.
    pub fn live_share(&self) -> LiveShare {
        LiveShare::of_steps(
            self.live_share.load(Ordering::Acquire),
            LiveShare::FULL.permille(),
        )
    }

    /// Set by the live control loop of [`crate::sched`]; [`LiveShare::FULL`] without one.
    pub fn set_live_share(&self, share: LiveShare) {
        self.live_share.store(share.permille(), Ordering::Release);
    }
}

/// Why a submission was not queued. Both carry the item back.
#[derive(Debug)]
pub enum SubmitError<T> {
    /// The item's class is full; retry after the hint.
    Busy(Busy<T>),
    /// The runner is shutting down.
    Closed(T),
}

/// Why a runner did not stop cleanly.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[non_exhaustive]
pub enum RunnerError {
    /// Its thread was still running a batch when the shutdown timeout passed.
    #[error("the {model} runner did not stop within {timeout:?}; {queued} items were still queued")]
    ShutdownTimeout {
        /// The model.
        model: ModelId,
        /// The timeout given.
        timeout: Duration,
        /// Items still queued.
        queued: usize,
    },
    /// Its thread panicked outside an executor call.
    #[error("the {0} runner thread panicked")]
    Panicked(ModelId),
}

struct State<T, K> {
    core: BatcherCore<T, K>,
    closing: bool,
}

struct Shared<T, K> {
    model: ModelId,
    state: Mutex<State<T, K>>,
    wake: Condvar,
    gate: Arc<Gate>,
    clock: Arc<dyn Clock>,
}

impl<T, K> Shared<T, K> {
    /// Every update of the state is a single batcher call or a flag, so a poisoned lock still
    /// holds a consistent batcher.
    fn lock(&self) -> MutexGuard<'_, State<T, K>> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// A cloneable submitter for a model runner.
pub struct RunnerHandle<T, K>(Arc<Shared<T, K>>);

impl<T, K> Clone for RunnerHandle<T, K> {
    fn clone(&self) -> Self {
        Self(Arc::clone(&self.0))
    }
}

impl<T, K> std::fmt::Debug for RunnerHandle<T, K> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RunnerHandle")
            .field("model", &self.0.model)
            .finish_non_exhaustive()
    }
}

impl<T, K: Clone + Eq + Hash> RunnerHandle<T, K> {
    /// Queue an item; never blocks.
    ///
    /// # Errors
    ///
    /// [`SubmitError::Busy`] when its class is full, [`SubmitError::Closed`] during shutdown.
    pub fn submit(&self, s: Submission<T, K>) -> Result<(), SubmitError<T>> {
        let now = self.0.clock.now();
        let mut st = self.0.lock();
        if st.closing {
            return Err(SubmitError::Closed(s.item));
        }
        st.core.submit(s, now).map_err(SubmitError::Busy)?;
        drop(st);
        self.0.wake.notify_one();
        Ok(())
    }

    /// Remove every queued item that matches `pred` (a cancelled job).
    pub fn cancel_where(&self, pred: impl Fn(&T) -> bool) -> Vec<T> {
        self.0.lock().core.cancel_where(pred)
    }

    /// Items waiting.
    pub fn queued(&self) -> usize {
        self.0.lock().core.len()
    }

    /// Makes the runner poll again now: the batcher's admission changed (the executor freed room,
    /// [`BatcherCore::admitting`]). The lock is taken first, so a runner between its poll and its
    /// wait cannot miss the wake.
    pub fn wake(&self) {
        drop(self.0.lock());
        self.0.wake.notify_all();
    }
}

/// An executor that keeps work in flight between batches (module docs, continuous batching).
pub trait Continuous<T, K> {
    /// Items it can take now; a batch is never larger. 0 takes nothing.
    fn room(&self) -> u32;
    /// Takes a batch of at most [`Self::room`] items.
    fn admit(&mut self, batch: Batch<T, K>);
    /// Advances the work in flight once; returns whether any is still in flight.
    fn step(&mut self) -> bool;
}

/// Runs the runner loop of [`ModelRunner::spawn_continuous`] with an executor built on the
/// runner thread.
pub struct Driver<T, K> {
    shared: Arc<Shared<T, K>>,
}

impl<T, K> std::fmt::Debug for Driver<T, K> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Driver")
            .field("model", &self.shared.model)
            .finish_non_exhaustive()
    }
}

impl<T, K: Clone + Eq + Hash> Driver<T, K> {
    /// Admits batches into `exec` and steps it until the runner shuts down and everything
    /// queued and in flight is done.
    pub fn drive(self, exec: &mut impl Continuous<T, K>) {
        run_continuous(&self.shared, exec);
    }
}

/// The thread of one model (module docs).
pub struct ModelRunner<T, K> {
    handle: RunnerHandle<T, K>,
    thread: Option<JoinHandle<()>>,
    done: mpsc::Receiver<()>,
}

impl<T, K> std::fmt::Debug for ModelRunner<T, K> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ModelRunner")
            .field("model", &self.handle.0.model)
            .finish_non_exhaustive()
    }
}

impl<T: Send + 'static, K: Clone + Eq + Hash + Send + 'static> ModelRunner<T, K> {
    /// Start the thread of `model`. `exec` runs each batch on it, owns the items, and answers
    /// each one through whatever reply channel the item carries.
    ///
    /// # Errors
    ///
    /// The OS refused the thread.
    pub fn spawn(
        model: ModelId,
        core: BatcherCore<T, K>,
        gate: Arc<Gate>,
        clock: Arc<dyn Clock>,
        exec: impl FnMut(Batch<T, K>) + Send + 'static,
    ) -> std::io::Result<Self> {
        let shared = Arc::new(Shared {
            model: model.clone(),
            state: Mutex::new(State {
                core,
                closing: false,
            }),
            wake: Condvar::new(),
            gate,
            clock,
        });
        let (done_tx, done) = mpsc::sync_channel(1);
        let worker = Arc::clone(&shared);
        let thread = std::thread::Builder::new()
            .name(format!("ot-model-{model}"))
            .spawn(move || {
                run(&worker, exec);
                // The receiver may be gone (the runner was dropped); nothing to tell then.
                let _ = done_tx.send(());
            })?;
        Ok(Self {
            handle: RunnerHandle(shared),
            thread: Some(thread),
            done,
        })
    }

    /// Start the thread of `model` for a continuous executor (module docs). `setup` runs on
    /// the thread: it builds the executor and hands it to [`Driver::drive`]. When `setup` returns
    /// without driving (the model could not be loaded), the runner refuses new items and drops
    /// the queued ones, whose owners see their reply channels close.
    ///
    /// # Errors
    ///
    /// The OS refused the thread.
    pub fn spawn_continuous(
        model: ModelId,
        core: BatcherCore<T, K>,
        gate: Arc<Gate>,
        clock: Arc<dyn Clock>,
        setup: impl FnOnce(Driver<T, K>) + Send + 'static,
    ) -> std::io::Result<Self> {
        let shared = Arc::new(Shared {
            model: model.clone(),
            state: Mutex::new(State {
                core,
                closing: false,
            }),
            wake: Condvar::new(),
            gate,
            clock,
        });
        let (done_tx, done) = mpsc::sync_channel(1);
        let worker = Arc::clone(&shared);
        let thread = std::thread::Builder::new()
            .name(format!("ot-model-{model}"))
            .spawn(move || {
                let driver = Driver {
                    shared: Arc::clone(&worker),
                };
                if catch_unwind(AssertUnwindSafe(|| setup(driver))).is_err() {
                    tracing::error!(model = %worker.model, "a model runner's setup panicked");
                }
                let dropped = {
                    let mut st = worker.lock();
                    st.closing = true;
                    st.core.cancel_where(|_| true)
                };
                if !dropped.is_empty() {
                    tracing::warn!(model = %worker.model, items = dropped.len(), "the runner stopped with items queued; they are dropped");
                }
                drop(dropped);
                let _ = done_tx.send(());
            })?;
        Ok(Self {
            handle: RunnerHandle(shared),
            thread: Some(thread),
            done,
        })
    }

    /// A submitter for producers on other threads.
    pub fn handle(&self) -> RunnerHandle<T, K> {
        self.handle.clone()
    }

    /// Refuse new items, run what is queued, and wait up to `timeout` for the thread.
    ///
    /// # Errors
    ///
    /// [`RunnerError::ShutdownTimeout`] when a batch is still running at the timeout (the
    /// thread finishes on its own and is detached); [`RunnerError::Panicked`].
    pub fn shutdown(mut self, timeout: Duration) -> Result<(), RunnerError> {
        self.close();
        let shared = &self.handle.0;
        match self.done.recv_timeout(timeout) {
            Ok(()) | Err(RecvTimeoutError::Disconnected) => {}
            Err(RecvTimeoutError::Timeout) => {
                return Err(RunnerError::ShutdownTimeout {
                    model: shared.model.clone(),
                    timeout,
                    queued: shared.lock().core.len(),
                });
            }
        }
        match self.thread.take().map(JoinHandle::join) {
            Some(Err(_)) => Err(RunnerError::Panicked(shared.model.clone())),
            _ => Ok(()),
        }
    }

    fn close(&self) {
        self.handle.0.lock().closing = true;
        self.handle.0.wake.notify_all();
    }
}

impl<T, K> Drop for ModelRunner<T, K> {
    /// Dropping without [`ModelRunner::shutdown`] still drains: the thread runs what is queued
    /// and exits on its own. Nothing waits here.
    fn drop(&mut self) {
        if self.thread.is_some() {
            self.handle.0.lock().closing = true;
            self.handle.0.wake.notify_all();
        }
    }
}

/// The thread's loop: dispatch what is due, sleep until the next deadline or a submission.
fn run<T, K: Clone + Eq + Hash>(shared: &Shared<T, K>, mut exec: impl FnMut(Batch<T, K>)) {
    let mut st = shared.lock();
    loop {
        let now = shared.clock.now();
        let live_open = shared.gate.live_open();
        let cap = st.core.cap_at(live_open, shared.gate.live_share());
        let next = if st.closing {
            match st.core.flush_within(now, live_open, cap) {
                Some(batch) => Poll::Ready(batch),
                None => return,
            }
        } else {
            st.core.poll_within(now, live_open, cap)
        };
        let wait = match next {
            Poll::Ready(batch) => {
                drop(st);
                let started = Instant::now();
                if catch_unwind(AssertUnwindSafe(|| exec(batch))).is_err() {
                    tracing::error!(model = %shared.model, "a model executor panicked; its batch is lost");
                }
                st = shared.lock();
                st.core.record_exec(started.elapsed());
                continue;
            }
            Poll::WaitUntil(at) => at.saturating_duration_since(now).min(MAX_IDLE_WAIT),
            Poll::Empty | Poll::Held => MAX_IDLE_WAIT,
        };
        st = shared
            .wake
            .wait_timeout(st, wait)
            .map_or_else(|e| e.into_inner().0, |(guard, _)| guard);
    }
}

/// The loop of a continuous executor: admit what is due and fits, step while work is in flight,
/// sleep only when idle.
fn run_continuous<T, K: Clone + Eq + Hash>(
    shared: &Shared<T, K>,
    exec: &mut impl Continuous<T, K>,
) {
    let mut in_flight = false;
    let mut st = shared.lock();
    loop {
        let now = shared.clock.now();
        let live_open = shared.gate.live_open();
        let room = exec
            .room()
            .min(st.core.cap_at(live_open, shared.gate.live_share()));
        let next = if room == 0 {
            None
        } else if st.closing {
            st.core.flush_within(now, live_open, room).map(Poll::Ready)
        } else {
            Some(st.core.poll_within(now, live_open, room))
        };
        let wait = match next {
            Some(Poll::Ready(batch)) => {
                drop(st);
                if catch_unwind(AssertUnwindSafe(|| exec.admit(batch))).is_err() {
                    tracing::error!(model = %shared.model, "a model executor panicked admitting a batch; it is lost");
                }
                in_flight = true;
                st = shared.lock();
                continue;
            }
            _ if in_flight => {
                drop(st);
                let started = Instant::now();
                in_flight = catch_unwind(AssertUnwindSafe(|| exec.step())).unwrap_or_else(|_| {
                    tracing::error!(model = %shared.model, "a model executor panicked stepping; its work in flight is lost");
                    false
                });
                st = shared.lock();
                st.core.record_exec(started.elapsed());
                continue;
            }
            _ if st.closing && st.core.is_empty() => return,
            Some(Poll::WaitUntil(at)) => at.saturating_duration_since(now).min(MAX_IDLE_WAIT),
            Some(Poll::Empty | Poll::Held) | None => MAX_IDLE_WAIT,
        };
        st = shared
            .wake
            .wait_timeout(st, wait)
            .map_or_else(|e| e.into_inner().0, |(guard, _)| guard);
    }
}
