//! The Whisper device thread (`ot-whisper-device`, plan `v080_whisper_loader_and_batch_invariance`
//! section 6.1): one long-lived OS thread that owns every CUDA object of the model, and the
//! [`DeviceLink`] other threads drive it through.
//!
//! **Why a thread of its own.** The CUDA runtime, the device weights and both lanes borrow one
//! another (`DeviceModel<'r>`, `CudaLane<'m, 'r>`), so they live in one stack frame; and a captured
//! graph must be used by one thread at a time: "graph objects are not internally synchronized"
//! and every call on one graph, even one that looks read-only, has to be serialised by the caller
//! (CUDA Runtime API, "Graph object thread safety",
//! <https://docs.nvidia.com/cuda/cuda-runtime-api/graphs-thread-safety.html>; cudakit's `Graph`
//! is `Send` but not `Sync` for that reason). One owner thread serialises by construction, and
//! keeps the graph safety contract (every buffer a graph touched outlives it at its address) a
//! fact of the frame rather than a documented invariant. The loop runs as long as the model is
//! served, so it is a dedicated `std::thread`, not tokio's blocking pool, which is for "bounded
//! blocking work" (<https://docs.rs/tokio/latest/tokio/task/fn.spawn_blocking.html>).
//!
//! **The protocol.** [`Command`]s run one at a time in arrival order, each answered on its own
//! one-slot reply channel. `Load` builds the frame ([`Device::with_resident`]) and serves
//! `Admit` and `Step` inside it; `Unload` and `Stop` end the frame, which is dropped before
//! `Unload` is answered. Every wait on an answer is bounded (the watchdog, below), and a stall or
//! a vanished thread trips `on_fault` (the engine's fault latch): it is never silently ignored. A
//! panic inside a command is caught, answered [`LinkError::Broken`] and reported; every later
//! command of that residency gets `Broken` too.
//!
//! **The watchdog measures a lack of progress, not a slow answer.** One `Step` encodes every
//! window waiting for a group (up to the batcher's `max_batch`, 12 on the CPU profile), then
//! decodes until the soonest group may finish, then aligns. On the CPU that one call outlasted a
//! 120 s wall-clock bound on the answer, which read it as a hang (release rehearsal 2026-12-21:
//! `large-v3-turbo`, three files at once on a loaded 48-thread host, `did not answer within
//! 120s`, every job cancelled and the engine stopped). So the frame counts
//! its finished units of work in a [`Progress`] (the CPU frames once per window encoded and once
//! per decoder step), and a caller gives up only when the stall bound passes with neither an
//! answer nor a tick. A CPU computation that is merely slow keeps ticking; a deadlock does not.
//! The CUDA frame never ticks: a step there is short, and a kernel or a stream
//! synchronisation that never returns (the hang this guards against) is caught exactly as
//! before, the bound counted from the moment the command was sent.
//!
//! **No deadlock.** The device thread never takes a work guard or a model handle and never calls
//! the registry; it only drops work, whose guards keep the model's work count above zero while
//! they live. An `unload` that holds the registry lock and waits here is sent only when that count
//! is zero, so no guard can be dropped here meanwhile, and no cycle exists. The runner thread never
//! holds its state lock across a call here (`run_continuous` drops it before `admit` and `step`),
//! and the feed this thread pumps takes only that lock.

use std::sync::Arc;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::thread::JoinHandle;
use std::time::Duration;

use ot_engine_gpu::LoadError;
use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::runner::Continuous;

use super::exec::{Kind, OnFault, Work};

mod progress;
mod serve;

pub(crate) use progress::Progress;

/// The longest a load (upload, tune file, capture) may take; a load does not tick.
pub(crate) const LOAD_TIMEOUT: Duration = Duration::from_secs(600);
/// The longest one `step` (encodes, a check's worth of decode steps, alignment) may go without
/// a tick: on the CPU, the longest single unit is one window's encoder pass.
pub(crate) const STEP_STALL: Duration = Duration::from_secs(120);
/// The longest an `admit` (featurisation; for detections, the encoder and the decode) may go
/// without a tick.
pub(crate) const ADMIT_STALL: Duration = Duration::from_secs(120);
/// The longest an unload (save the tune file, drop the frame) may take; the registry's lock is
/// held meanwhile. An unload does not tick.
pub(crate) const UNLOAD_TIMEOUT: Duration = Duration::from_secs(60);
/// How often a batch waiting for the registry to make room asks again, at most.
pub(crate) const LOAD_POLL: Duration = Duration::from_millis(250);

/// Commands the thread may hold at once. Callers wait for each answer, so only a caller that
/// timed out can leave one behind; a full queue is a broken thread.
const COMMAND_QUEUE: usize = 8;

/// What the device thread runs. Each carries its own one-slot reply channel.
pub(crate) enum Command {
    /// Build the frame inside `budget` bytes (`None`: unbudgeted); the answer is the decode
    /// lane's room.
    Load {
        budget: Option<u64>,
        reply: SyncSender<Result<u32, LoadError>>,
    },
    /// Admit a batch into the lanes.
    Admit {
        batch: Batch<Work, Kind>,
        reply: SyncSender<Result<Reply, LinkError>>,
    },
    /// Advance the work in flight once.
    Step {
        reply: SyncSender<Result<Reply, LinkError>>,
    },
    /// Drop the frame, then answer.
    Unload { reply: SyncSender<()> },
    /// Drop the frame and end the thread.
    Stop,
}

/// The device thread's answer to `Admit` and `Step`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Reply {
    /// Work is still in flight.
    pub(crate) busy: bool,
    /// Items the lanes can take now.
    pub(crate) room: u32,
}

/// Why a call to the device thread returned no answer.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub(crate) enum LinkError {
    #[error("the Whisper device thread did not answer within {0:?}")]
    Timeout(Duration),
    #[error("the Whisper device thread made no progress for {0:?}")]
    Stalled(Duration),
    #[error("the Whisper device thread is gone")]
    Gone,
    #[error("the model is not resident")]
    NotResident,
    #[error("the Whisper device is broken: {0}")]
    Broken(String),
}

/// What the frame serves: the executor of `exec.rs`, or a test's.
pub(crate) trait Resident: Continuous<Work, Kind> {
    /// Whether work is still in flight.
    fn busy(&self) -> bool;
}

/// How ended a frame's service.
pub(crate) enum Exit {
    /// `Unload`: answered once the frame is dropped.
    Unloaded(SyncSender<()>),
    /// `Stop`, or every link is gone.
    Stopped,
}

/// What builds the frame on the device thread.
pub(crate) trait Device: Send + 'static {
    /// Builds the frame inside `budget` bytes (`None`: unbudgeted), runs `serve` inside it, and
    /// drops the frame before returning what `serve` returned. A frame whose units of work can
    /// take long (the CPU's) ticks `progress` as it finishes each.
    ///
    /// # Errors
    ///
    /// Why the frame did not build; nothing it allocated stays allocated.
    fn with_resident(
        &mut self,
        budget: Option<u64>,
        progress: &Progress,
        serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
    ) -> Result<Exit, String>;
}

/// The device thread itself, joined with a bound.
#[derive(Debug)]
pub(crate) struct DeviceThread {
    thread: JoinHandle<()>,
    done: Receiver<()>,
}

impl DeviceThread {
    /// Waits up to `timeout` for the thread to end. A thread that does not is reported and left
    /// to finish on its own, never killed.
    ///
    /// # Errors
    ///
    /// [`LinkError::Timeout`]; [`LinkError::Broken`] when the thread panicked.
    pub(crate) fn join(self, timeout: Duration) -> Result<(), LinkError> {
        match self.done.recv_timeout(timeout) {
            Ok(()) | Err(RecvTimeoutError::Disconnected) => {}
            Err(RecvTimeoutError::Timeout) => return Err(LinkError::Timeout(timeout)),
        }
        self.thread
            .join()
            .map_err(|_| LinkError::Broken("the device thread panicked".into()))
    }
}

/// The `Send + Sync` handle on the device thread.
pub(crate) struct DeviceLink {
    tx: SyncSender<Command>,
    on_fault: OnFault,
    progress: Progress,
}

impl std::fmt::Debug for DeviceLink {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DeviceLink").finish_non_exhaustive()
    }
}

impl DeviceLink {
    /// Starts the device thread over `device`; nothing is built until [`Self::load`].
    ///
    /// # Errors
    ///
    /// The OS refused the thread.
    pub(crate) fn spawn(
        device: impl Device,
        on_fault: OnFault,
    ) -> std::io::Result<(Arc<Self>, DeviceThread)> {
        let (tx, rx) = mpsc::sync_channel(COMMAND_QUEUE);
        let (done_tx, done) = mpsc::sync_channel(1);
        let fault = Arc::clone(&on_fault);
        let progress = Progress::default();
        let ticks = progress.clone();
        let thread = std::thread::Builder::new()
            .name("ot-whisper-device".into())
            .spawn(move || {
                serve::run(device, &rx, &fault, &ticks);
                // Nobody waits when the thread ends without a shutdown.
                let _ = done_tx.send(());
            })?;
        Ok((
            Arc::new(Self {
                tx,
                on_fault,
                progress,
            }),
            DeviceThread { thread, done },
        ))
    }

    /// Builds the frame inside `budget` bytes (`None`: unbudgeted) and returns the decode lane's
    /// room.
    ///
    /// # Errors
    ///
    /// The build failed (nothing stays allocated), or the thread did not answer in `timeout`;
    /// a build that answers late is then dropped at once.
    pub(crate) fn load(&self, budget: Option<u64>, timeout: Duration) -> Result<u32, LoadError> {
        match self.call(|reply| Command::Load { budget, reply }, timeout) {
            Ok(answer) => answer,
            Err(e) => {
                if matches!(e, LinkError::Stalled(_)) {
                    let (reply, _) = mpsc::sync_channel(1);
                    let _ = self.tx.try_send(Command::Unload { reply });
                }
                Err(LoadError::Failed(e.to_string()))
            }
        }
    }

    /// Admits `batch`; on any error its items have already failed.
    ///
    /// # Errors
    ///
    /// [`LinkError`]; [`LinkError::Stalled`] after `stall` with no answer and no progress.
    pub(crate) fn admit(
        &self,
        batch: Batch<Work, Kind>,
        stall: Duration,
    ) -> Result<Reply, LinkError> {
        self.call(|reply| Command::Admit { batch, reply }, stall)?
    }

    /// Advances the work in flight once.
    ///
    /// # Errors
    ///
    /// [`LinkError`]; [`LinkError::Stalled`] after `stall` with no answer and no progress.
    pub(crate) fn step(&self, stall: Duration) -> Result<Reply, LinkError> {
        self.call(|reply| Command::Step { reply }, stall)?
    }

    /// Drops the frame (after saving the tune file) and returns once it is gone.
    ///
    /// # Errors
    ///
    /// [`LinkError`]: the frame may still be held.
    pub(crate) fn unload(&self, timeout: Duration) -> Result<(), LinkError> {
        self.call(|reply| Command::Unload { reply }, timeout)
    }

    /// Asks the thread to drop its frame and end, after the commands already queued; never
    /// waits.
    pub(crate) fn stop(&self) {
        let _ = self.tx.try_send(Command::Stop);
    }

    /// Sends a command and waits for its answer for as long as the device thread makes progress,
    /// giving up once `stall` passes with neither (module docs). A stall or a thread that is gone
    /// trips `on_fault`; a batch that never reached the thread fails here.
    fn call<T>(
        &self,
        command: impl FnOnce(SyncSender<T>) -> Command,
        stall: Duration,
    ) -> Result<T, LinkError> {
        let (reply, answer) = mpsc::sync_channel(1);
        let error = match self.tx.try_send(command(reply)) {
            Ok(()) => match progress::wait(&answer, &self.progress, stall) {
                Ok(t) => return Ok(t),
                Err(e) => e,
            },
            Err(TrySendError::Full(c)) => {
                serve::refuse(c, "its command queue is full");
                LinkError::Broken("the device thread's command queue is full".into())
            }
            Err(TrySendError::Disconnected(c)) => {
                serve::refuse(c, "it is gone");
                LinkError::Gone
            }
        };
        (self.on_fault)(&error.to_string());
        Err(error)
    }
}

#[cfg(test)]
mod tests;
