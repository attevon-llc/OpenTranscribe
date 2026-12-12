//! Results leave the device thread: the executor hands each check's finished windows, in each
//! job's window order, to one delivery thread, which runs the host work a result needs (the
//! DTW word alignment, the segments on the file's timeline, AlignAtt's word timing: `build`) and
//! sends it to the job's sink. The device thread goes back to the lane at once, so the next step
//! graphs are queued while a window is turned into words, and a job whose reader is slow holds
//! back only the results behind it, not the card (plan GS-W step W3).
//!
//! One thread, fed in check order, keeps each job's results in window order and each job's
//! timeline (state carried from window to window) on one thread. The channel is bounded in
//! windows ([`BACKLOG`]): when the delivery thread falls that far behind, the device thread
//! waits. A cancelled job's windows
//! are not built, and a job that ended without its last window is handed over as ended, so its
//! timeline is dropped (`open`).
//!
//! **Failures stay where they happen.** A panic while one result is built is caught: that window
//! fails alone (a [`WindowFailure`]), its job's timeline is dropped (an unwind may have left it
//! half updated), and the thread goes on with the next result. If the thread is gone anyway, the
//! first send that finds it gone trips `on_fault` (the engine's fault latch) and tells the
//! executor, which marks itself broken: as with the device thread (`resident`), a vanished thread
//! is never silently ignored. Every window handed over after that fails on its job's sink.

mod build;
#[cfg(test)]
mod tests;

use std::any::Any;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::thread::JoinHandle;

use ot_whisper::pipeline::Delivered;

use super::exec::{JobPlan, OnFault, Tag};
use super::text::WhisperText;
use crate::backend::{WindowFailure, WindowOutcome};
use crate::error::AsrError;
use crate::types::WindowResult;

/// Windows the delivery thread may fall behind before the device thread waits.
///
/// Counted in windows, not checks, because each window carries its alignment to the delivery
/// thread. A batch window's matrix is at most 449 rows (`<|notimestamps|>` and the decoder's
/// 448 positions) by 1,500 encoder frames of `f32` (about 2.7 MB), so the backlog holds at most about 172 MB of them; a live
/// update carries its captured attention instead, and a live session has one update in flight.
/// 64 windows is eight checks of an eight-group lane, enough to cover DTW falling behind for a
/// moment without letting a stalled reader hold gigabytes (the earlier bound, 256 checks of up
/// to eight windows each, allowed several).
const BACKLOG: usize = 64;

/// The host work that turns a finished window into its result, run on the delivery thread.
pub(super) trait Build: Send + 'static {
    /// Takes window `d` of `job` and returns every result of the job now complete, by index, in
    /// window order: this window's (its result, or its own failure, or why the result cannot be
    /// built); or, while an open job is not sealed, nothing yet, the window held until a window
    /// handed over after the seal (the job's last always is) brings it out.
    fn result(
        &mut self,
        job: &Arc<JobPlan>,
        d: Delivered<Tag>,
    ) -> Vec<(u32, Result<WindowResult, AsrError>)>;

    /// Drops what is kept for job `job` (its last window is out, or its state is unknown) and
    /// returns the windows it held, which then have no result.
    fn forget(&mut self, job: u64) -> Vec<u32>;
}

/// What the device thread hands the delivery thread, one window at a time ([`BACKLOG`]).
enum Handed {
    /// A finished window, after its job's earlier ones.
    Window(Box<Delivered<Tag>>),
    /// Jobs that ended without their last window.
    Ended(Vec<u64>),
}

/// The delivery thread has stopped; the reason, as `on_fault` was told it.
#[derive(Debug)]
pub(super) struct Stopped(pub(super) String);

/// The delivery thread and the channel into it. Dropping it delivers what was handed over,
/// then joins the thread.
pub(super) struct Deliverer {
    tx: Option<SyncSender<Handed>>,
    thread: Option<JoinHandle<()>>,
    on_fault: OnFault,
    stopped: Option<String>,
}

impl std::fmt::Debug for Deliverer {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Deliverer")
            .field("stopped", &self.stopped)
            .finish_non_exhaustive()
    }
}

impl Deliverer {
    /// Starts the delivery thread of a model whose features have `n_mels` bins; `on_fault` is
    /// told once if the thread is found gone.
    ///
    /// # Errors
    ///
    /// The OS refused the thread.
    pub(super) fn spawn(
        text: Arc<WhisperText>,
        n_mels: usize,
        on_fault: OnFault,
    ) -> std::io::Result<Self> {
        Self::start(build::Results::new(text, n_mels), on_fault)
    }

    fn start(mut build: impl Build, on_fault: OnFault) -> std::io::Result<Self> {
        let (tx, rx) = channel();
        let thread = std::thread::Builder::new()
            .name("ot-whisper-deliver".into())
            .spawn(move || run(&mut build, &rx))?;
        Ok(Self {
            tx: Some(tx),
            thread: Some(thread),
            on_fault,
            stopped: None,
        })
    }

    /// Hands `batch` (each job's results in window order) to the delivery thread, a window at a
    /// time; waits while [`BACKLOG`] windows are ahead of it.
    ///
    /// # Errors
    ///
    /// [`Stopped`] the first time the thread is found gone (`on_fault` has been told). The
    /// windows not handed over, and those of every later call, fail on their jobs' sinks
    /// instead.
    pub(super) fn send(&mut self, batch: Vec<Delivered<Tag>>) -> Result<(), Stopped> {
        let mut sent = Ok(());
        for d in batch {
            let handed = self.hand(Handed::Window(Box::new(d)));
            if sent.is_ok() {
                sent = handed;
            }
        }
        sent
    }

    /// Tells the delivery thread that `jobs` ended without their last window, so it drops their
    /// timelines.
    ///
    /// # Errors
    ///
    /// As [`Self::send`].
    pub(super) fn end(&mut self, jobs: Vec<u64>) -> Result<(), Stopped> {
        if jobs.is_empty() {
            return Ok(());
        }
        self.hand(Handed::Ended(jobs))
    }

    fn hand(&mut self, handed: Handed) -> Result<(), Stopped> {
        if let Some(reason) = &self.stopped {
            fail(handed, reason);
            return Ok(());
        }
        let Some(tx) = &self.tx else {
            return Ok(());
        };
        let Err(returned) = tx.send(handed) else {
            return Ok(());
        };
        let reason = "the native Whisper delivery thread has stopped".to_owned();
        tracing::error!("{reason}; every later window of the model fails");
        (self.on_fault)(&reason);
        fail(returned.0, &reason);
        self.stopped = Some(reason.clone());
        Err(Stopped(reason))
    }
}

impl Drop for Deliverer {
    fn drop(&mut self) {
        drop(self.tx.take());
        if let Some(thread) = self.thread.take()
            && thread.join().is_err()
        {
            tracing::error!("the native Whisper delivery thread panicked");
        }
    }
}

/// The channel into the delivery thread, [`BACKLOG`] windows deep.
fn channel() -> (SyncSender<Handed>, Receiver<Handed>) {
    sync_channel(BACKLOG)
}

/// The delivery thread: every result built and sent, in the order handed over; a cancelled
/// job's windows are not built, and an ended job's timeline is dropped.
fn run(build: &mut impl Build, rx: &Receiver<Handed>) {
    for handed in rx {
        match handed {
            Handed::Window(d) => {
                let job = Arc::clone(&d.tag.job);
                if job.cancel.is_cancelled() {
                    // Nobody reads its results, nor those it held.
                    build.forget(job.id);
                    continue;
                }
                for outcome in outcomes(build, &job, *d) {
                    // The receiver is gone when the job ended; the result has no reader then.
                    let _ = job.sink.blocking_send(outcome);
                }
            }
            Handed::Ended(jobs) => {
                for job in jobs {
                    // Nobody reads the results of a job that ended.
                    build.forget(job);
                }
            }
        }
    }
}

/// The outcomes window `d` completes (`Build::result`). A panic while they are built fails
/// this window, and every window of its job held so far, which would otherwise never answer.
fn outcomes(build: &mut impl Build, job: &Arc<JobPlan>, d: Delivered<Tag>) -> Vec<WindowOutcome> {
    let index = d.index;
    let built = catch_unwind(AssertUnwindSafe(|| build.result(job, d)));
    let ready = built.unwrap_or_else(|panic| {
        // The unwind may have left the job's timeline half updated: its next window starts
        // a fresh one.
        let held = build.forget(job.id);
        let reason = format!(
            "building the window's result panicked: {}",
            panic_message(&*panic)
        );
        tracing::error!(job = job.id, window = index, "{reason}");
        held.into_iter()
            .chain(std::iter::once(index))
            .map(|i| (i, Err(AsrError::Backend(reason.clone()))))
            .collect()
    });
    let last = job.last_index();
    if ready.iter().any(|&(i, _)| i == last) {
        build.forget(job.id);
    }
    ready
        .into_iter()
        .map(|(index, result)| result.map_err(|error| WindowFailure { index, error }))
        .collect()
}

/// The text a panic was raised with, when it has one.
fn panic_message(panic: &(dyn Any + Send)) -> &str {
    panic
        .downcast_ref::<&str>()
        .copied()
        .or_else(|| panic.downcast_ref::<String>().map(String::as_str))
        .unwrap_or("a panic without a message")
}

/// Fails the window `handed` holds, if any, on its job's sink with `reason`.
fn fail(handed: Handed, reason: &str) {
    let Handed::Window(d) = handed else {
        return;
    };
    let job = &d.tag.job;
    if !job.cancel.is_cancelled() {
        // The receiver is gone when the job ended; the failure has no reader then.
        let _ = job.sink.blocking_send(Err(WindowFailure {
            index: d.index,
            error: AsrError::Backend(reason.to_owned()),
        }));
    }
}
