//! The backend traits: a backend plans windows from the VAD stream,
//! accepts them without blocking, and hands results back on a bounded [`WindowSink`].

use std::sync::Arc;
use std::task::{Context, Poll, Wake, Waker};
use std::time::Instant;

use ot_engine_audio::spool::PcmRead;
use ot_engine_core::JobCtx;
use ot_engine_vad::VadFrames;
use tokio::sync::mpsc;

use crate::descriptors::ModelDescriptor;
use crate::error::AsrError;
use crate::options::AsrOptions;
use crate::types::{AsrCapabilities, LanguageScore, WindowResult, WindowSpec};

/// Where a backend reads a job's audio.
///
/// Only the host arm exists today. The device arm (`DevicePcmView`) is added when device PCM
/// lands; the enum is non-exhaustive so a backend in another crate must match with a fallback
/// arm that answers [`AsrError::Unsupported`]. Inside this crate the attribute has no effect: a
/// match here names every arm and stops compiling when one is added.
#[derive(Clone, Copy)]
#[non_exhaustive]
pub enum PcmSource<'a> {
    /// The host spool, read by range.
    Host(&'a dyn PcmRead),
}

impl std::fmt::Debug for PcmSource<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PcmSource").finish_non_exhaustive()
    }
}

/// A hold on a model's place on the card ([`AsrBackend::hold`]); dropping it lets the model be
/// evicted again once no window of it is queued or in flight either.
pub type ModelHold = Box<dyn Send + Sync>;

/// A window that failed, with the window it belongs to.
#[derive(Debug, thiserror::Error)]
#[error("window {index}: {error}")]
pub struct WindowFailure {
    /// The window's [`WindowSpec::index`].
    pub index: u32,
    /// What went wrong.
    #[source]
    pub error: AsrError,
}

/// One window's outcome, as it arrives on the sink.
pub type WindowOutcome = Result<WindowResult, WindowFailure>;

/// The receiving side of a [`WindowSink`] went away (the job ended); the result is dropped.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
#[error("the window results receiver is gone")]
pub struct SinkClosed;

/// Where a backend sends window results, in any order. Bounded: a slow consumer makes the
/// backend wait, never grow a queue. Clones share the channel.
#[derive(Debug, Clone)]
pub struct WindowSink {
    tx: mpsc::Sender<WindowOutcome>,
}

/// The job's end of the window channel; the reorder buffer reads it.
#[derive(Debug)]
pub struct WindowStream {
    rx: mpsc::Receiver<WindowOutcome>,
}

/// A bounded window channel holding at most `capacity` results (at least 1).
#[must_use]
pub fn window_channel(capacity: usize) -> (WindowSink, WindowStream) {
    let (tx, rx) = mpsc::channel(capacity.max(1));
    (WindowSink { tx }, WindowStream { rx })
}

impl WindowSink {
    /// Sends from async code, waiting for room.
    ///
    /// # Errors
    ///
    /// [`SinkClosed`] when the stream was dropped.
    pub async fn send(&self, outcome: WindowOutcome) -> Result<(), SinkClosed> {
        self.tx.send(outcome).await.map_err(|_| SinkClosed)
    }

    /// Sends from a backend's own worker thread, blocking it until there is room. Must not be
    /// called on a tokio worker thread (tokio panics there by design).
    ///
    /// # Errors
    ///
    /// [`SinkClosed`] when the stream was dropped.
    pub fn blocking_send(&self, outcome: WindowOutcome) -> Result<(), SinkClosed> {
        self.tx.blocking_send(outcome).map_err(|_| SinkClosed)
    }
}

impl WindowStream {
    /// The next outcome; `None` once every sink is dropped and the channel is drained.
    pub async fn recv(&mut self) -> Option<WindowOutcome> {
        self.rx.recv().await
    }

    /// As [`recv`](Self::recv), from a thread outside the runtime.
    pub fn blocking_recv(&mut self) -> Option<WindowOutcome> {
        self.rx.blocking_recv()
    }

    /// As [`blocking_recv`](Self::blocking_recv), but gives up at `deadline`.
    ///
    /// A backend that never answers (a stuck model call) would otherwise hold the calling thread
    /// for good. The wait is `Receiver::poll_recv` driven by a waker that unparks this thread,
    /// the pattern `std::task::Wake` documents for a minimal executor, so it needs no runtime.
    ///
    /// # Errors
    ///
    /// [`DeadlineElapsed`] when nothing arrived by `deadline` and the channel is still open.
    pub fn blocking_recv_until(
        &mut self,
        deadline: Instant,
    ) -> Result<Option<WindowOutcome>, DeadlineElapsed> {
        let waker = Waker::from(Arc::new(Unpark(std::thread::current())));
        let mut cx = Context::from_waker(&waker);
        loop {
            if let Poll::Ready(outcome) = self.rx.poll_recv(&mut cx) {
                return Ok(outcome);
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(DeadlineElapsed);
            }
            std::thread::park_timeout(left);
        }
    }
}

/// [`WindowStream::blocking_recv_until`] reached its deadline with the channel still open.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
#[error("no window outcome before the deadline")]
pub struct DeadlineElapsed;

struct Unpark(std::thread::Thread);

impl Wake for Unpark {
    fn wake(self: Arc<Self>) {
        self.0.unpark();
    }
}

/// Windows to run and where their results go: one `submit` call's work.
#[derive(Debug)]
pub struct Submission {
    /// The windows, each read from the job's PCM by its spans.
    pub windows: Vec<WindowSpec>,
    /// Where each window's outcome is sent.
    pub sink: WindowSink,
}

/// A loaded ASR model behind one runtime.
pub trait AsrBackend: Send + Sync {
    /// What the model is.
    fn descriptor(&self) -> &ModelDescriptor;

    /// What the loaded backend can do.
    fn capabilities(&self) -> &AsrCapabilities;

    /// Whether the backend can take work at all, asked before a job spends effort elsewhere (a
    /// job that also diarizes would otherwise diarize first and lose it when recognition is
    /// refused). Never blocks and loads nothing; a model that waits only for memory another
    /// process holds is admitted, one that no budget could hold is not. The default admits.
    ///
    /// # Errors
    ///
    /// [`AsrError::ExceedsBudget`] when the model can never be placed under the VRAM budget.
    fn admit(&self) -> Result<(), AsrError> {
        Ok(())
    }

    /// Keeps the model on the card for as long as the returned guard lives, whether or not a
    /// window is in flight: a live session holds it from open to close, so a batch job's load
    /// never evicts the model between two of the session's windows. Loads nothing and never
    /// blocks. `None` for a backend outside a card's model registry, which nothing evicts.
    ///
    /// # Errors
    ///
    /// [`AsrError::Backend`] when the model is no longer registered.
    fn hold(&self) -> Result<Option<ModelHold>, AsrError> {
        Ok(None)
    }

    /// The deployment chose this model: a job that runs the deployment's choice (not a model a
    /// file named), or a live session naming it. The card keeps it when it is idle, and only it
    /// of its group (`ModelRegistry::keep`). Nothing for a backend outside a card's model
    /// registry, which nothing evicts.
    fn keep(&self) {}

    /// A planner that turns newly final speech into windows for this backend. Pure and
    /// incremental; it never touches a device.
    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner>;

    /// Enqueues `work.windows` and returns at once. Results arrive on `work.sink` in any order,
    /// tagged with their index; each has passed [`crate::calibration::finish_segments`].
    ///
    /// # Errors
    ///
    /// [`AsrError::Busy`] instead of blocking when the backend's queue cannot take all of the
    /// windows (none is taken); [`AsrError::Unsupported`] for a PCM source or option it does
    /// not serve; [`AsrError::Cancelled`] when the job is already cancelled.
    fn submit(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError>;

    /// As [`submit`](Self::submit), for a spool the job holds by `Arc`.
    ///
    /// A backend that reads the audio only as its windows reach the device (Parakeet reads one
    /// slice of a few minutes at a time, so a four-hour file never sits in host memory whole)
    /// keeps the handle and overrides this; every other backend reads inside the call, and the
    /// default hands it the borrowed reader.
    ///
    /// # Errors
    ///
    /// As [`submit`](Self::submit).
    fn submit_shared(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn PcmRead>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.submit(ctx, PcmSource::Host(&*pcm), opts, work)
    }

    /// Opens a job whose windows are handed over while the VAD scan still plans them, so the
    /// model starts on the first windows before the scan ends ([`OpenJob`]). Results arrive on
    /// `sink` as for [`submit`](Self::submit), and every result equals the one a single
    /// submission of all the windows gives. Never blocks and reads no audio.
    ///
    /// `None` (the default) when the backend takes a job's windows only in one submission, or
    /// not for these options: the caller then submits them once the plan is complete.
    ///
    /// # Errors
    ///
    /// As [`submit`](Self::submit), for what can be told before any window is seen.
    fn open(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn PcmRead>,
        opts: &AsrOptions,
        sink: WindowSink,
    ) -> Result<Option<Box<dyn OpenJob>>, AsrError> {
        let _ = (ctx, pcm, opts, sink);
        Ok(None)
    }
}

/// A job opened with [`AsrBackend::open`]: its windows in index order from 0, over any number
/// of [`add`](Self::add) calls, the last ones with [`seal`](Self::seal), which says the
/// recording is complete. The planner's push that sees the complete scan hands out the last
/// windows; they go with the seal.
///
/// Dropping the job unsealed abandons it (the job failed elsewhere, or was cancelled): windows
/// not yet decoded are dropped and no result is delivered for any window after that.
pub trait OpenJob: Send {
    /// Queues `windows`, the next ones in index order. Never blocks and reads no audio.
    ///
    /// # Errors
    ///
    /// As [`AsrBackend::submit`], and [`AsrError::Unsupported`] for a window out of order.
    fn add(&mut self, windows: Vec<WindowSpec>) -> Result<(), AsrError>;

    /// Queues the last `windows` and closes the job: the recording is complete and no window
    /// follows. Never blocks and reads no audio.
    ///
    /// # Errors
    ///
    /// As [`add`](Self::add).
    fn seal(self: Box<Self>, windows: Vec<WindowSpec>) -> Result<(), AsrError>;
}

/// Turns the VAD stream of one job into windows, as the stream grows.
pub trait WindowPlanner: Send {
    /// The windows that became final with the frames scanned so far. `pcm_len` is the samples
    /// readable now.
    fn push(&mut self, vad: &VadFrames, pcm_len: u64) -> Vec<WindowSpec>;

    /// Every window still open, once the recording (of `pcm_len` samples) is fully scanned.
    fn finish(&mut self, pcm_len: u64) -> Vec<WindowSpec>;
}

/// Spoken-language identification over probe windows.
pub trait LanguageIdentifier: Send + Sync {
    /// Scores for each probe, in descending probability.
    ///
    /// The call blocks, so it must return by `ctx.deadline` (with an error when the model has
    /// not answered by then), and work for a cancelled `ctx` is not started: a live window's
    /// identification relies on both, as a decode relies on its stream's deadline.
    ///
    /// # Errors
    ///
    /// As [`AsrBackend::submit`] ([`AsrError::Cancelled`] for a cancelled job), and
    /// [`AsrError::Backend`] when the model call fails or does not answer by the deadline.
    fn detect(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError>;

    /// How many of `probes`, from the first, [`detect`](Self::detect) reads: `Some(k)` when
    /// detection over `probes[..k]` answers exactly as detection over any longer list that
    /// starts with them, so a caller holding only the first windows of a growing plan can ask
    /// before the plan is complete. `None` (the default) when it reads more than these, or
    /// every probe.
    fn probes_read(&self, probes: &[WindowSpec]) -> Option<usize> {
        let _ = probes;
        None
    }
}
