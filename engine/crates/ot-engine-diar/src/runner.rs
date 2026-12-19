//! The model runner: the one OS thread that owns the loaded models.
//!
//! speakrs' models are `&mut` and used by one thread at a time, so a single thread takes work
//! from one [`ClassQueue`] and runs it: **diarization units** (one recording, or up to
//! `max_files_per_unit` of the same class), **embed units** (windows from any waiting
//! requests, up to `max_windows_per_unit`) and **live units** (one tick of live diarization:
//! the segmentation of every session's window, or the masked embeddings of their local
//! speakers, as one backend call; they are already batched across sessions by their caller and
//! do not wait for company). One queue, not one per kind, because one class
//! order has to hold across both: an interactive embed queued behind three bulk files runs
//! after the unit in flight and before the other two files.
//!
//! Clustering is the CPU half. After a unit's GPU work the runner hands each recording to a
//! small bounded pool of CPU threads and takes the next unit at once, so clustering of file N
//! overlaps the GPU work of file N+1 (the documented `run_inference_only` / `post_inference`
//! split). A full pool blocks the runner: that is the `diar_post` edge.
//!
//! speakrs has no cancel or step hook, so a job cancelled while it is on the GPU cannot be
//! interrupted. Its result is dropped, its clustering is skipped, and its admission budget
//! stays charged until the unit returns because the work holds a [`PermitHold`].
//!
//! **Live before batch.** A unit is never interrupted, so a live tick that arrives during a
//! batch unit waits for it. Live is first in the queue's order, and two bounded holds keep a
//! loaded batch queue from taking the runner between a tick's calls: after a tick's segmentation
//! the runner waits a few milliseconds for its embedding call (otherwise the next batch unit
//! starts in the gap and the tick waits a whole unit more), and after a batch unit, while live
//! sessions are diarized, it waits up to `live_reserve` (one tick) for the next tick. Batch
//! therefore gives up at most one tick period per batch unit and is never starved; live waits at
//! most the unit in flight. A runner given a live runner of its own ([`Runner::with_live_runner`],
//! over a second copy of the models, which speakrs loads on a CUDA stream of its own) sends every
//! live unit there instead: no live unit reaches this queue, so a tick never waits for a batch
//! unit and the holds never start.
//!
//! The thread blocks on the async queue through `Handle::block_on`, the pattern of the tokio
//! docs' "Bridging with sync code" (<https://tokio.rs/tokio/topics/bridging>): the thread is
//! not a runtime worker, so blocking it cannot stall the runtime.

use std::panic::AssertUnwindSafe;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, SyncSender};
use std::sync::{Arc, Mutex, OnceLock, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use ot_engine_core::job::JobMeter;
use ot_engine_core::metrics::{
    EngineMetrics, ModelClassLabels, ModelLabel, ModelOp, ModelOpLabels, ModelOpPhaseLabels,
    ModelOutcome, ModelOutcomeLabels, ModelPhase,
};
use ot_engine_core::queue::Queued;
use ot_engine_core::transfer::{HostMemory, Transfer, TransferKind, TransferMeter};
use ot_engine_core::{
    AudioSeconds, Class, ClassQueue, FaultLatch, JobCtx, PermitHold, QueueConfig, StageName,
};
use tokio::runtime::Handle;
use tokio::sync::oneshot;
use tokio_util::sync::CancellationToken;

use crate::backend::{DiarBackend, DiarCapabilities, Finisher, HostPcm};
use crate::error::DiarError;
use crate::h2d::{self, Geometry};
use crate::types::{DiarInput, DiarOptions, DiarTimings, Diarization, Vector};

mod live;

use self::live::{LiveHold, LiveWork};

const MODEL: ModelLabel = ModelLabel::SpeakrsCommunity1;
const SAMPLE_RATE: f64 = 16_000.0;

/// Sizes and waits of the runner; the server reads them from `[models.speakrs-community1]`.
#[derive(Debug, Clone, PartialEq)]
pub struct RunnerConfig {
    /// Diarization works that may wait (`diar.queue_size`).
    pub diar_queue_size: usize,
    /// Embed works that may wait (`embed.queue_size`).
    pub embed_queue_size: usize,
    /// Recordings in one diarization unit (`diar.max_files_per_unit`).
    pub max_files_per_unit: usize,
    /// Windows in one embed unit (`embed.max_windows_per_unit`).
    pub max_windows_per_unit: usize,
    /// How long a diarization unit waits to fill (`diar.max_queue_delay_us`).
    pub diar_queue_delay: Duration,
    /// How long an embed unit waits to fill (`embed.max_queue_delay_us`).
    pub embed_queue_delay: Duration,
    /// CPU threads that cluster (`min(4, cores / 4)`, at least 1).
    pub finish_workers: usize,
    /// Finished inferences that may wait for a CPU thread (`pipeline.edges.diar_post`).
    pub finish_capacity: usize,
    /// `admission.backfill_min_share`.
    pub backfill_min_share: f64,
    /// The longest the runner holds batch work back for live diarization after a batch unit
    /// while live sessions are being diarized (`live.diar.tick_ms`: a tick is due within it);
    /// zero never holds (module docs, "Live before batch").
    pub live_reserve: Duration,
    /// How long after a tick's segmentation the runner waits for the same tick's embedding call
    /// before taking batch work ([`DEFAULT_LIVE_FOLLOW_UP`]: the caller's wake-up).
    pub live_follow_up: Duration,
}

/// The default [`RunnerConfig::live_follow_up`]: the embedding call is made the moment the
/// segmentation is answered, so this only covers the caller's wake-up.
pub const DEFAULT_LIVE_FOLLOW_UP: Duration = Duration::from_millis(25);

/// What `diarize` needs besides the job's context.
pub struct DiarRequest {
    /// The recording.
    pub audio: Arc<dyn HostPcm>,
    /// An id for the RTTM output.
    pub file_id: String,
    /// What the request asks of diarization.
    pub opts: DiarOptions,
}

impl std::fmt::Debug for DiarRequest {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DiarRequest")
            .field("file_id", &self.file_id)
            .finish_non_exhaustive()
    }
}

type DiarReply = oneshot::Sender<Result<Diarization, DiarError>>;
type EmbedResponse = oneshot::Sender<Vec<Result<Vector, DiarError>>>;

struct Common {
    id: u64,
    cancel: CancellationToken,
    hold: PermitHold,
    meter: Arc<JobMeter>,
}

struct DiarWork {
    common: Common,
    audio: Arc<dyn HostPcm>,
    file_id: String,
    opts: DiarOptions,
    reply: DiarReply,
}

struct EmbedWork {
    common: Common,
    windows: Vec<Vec<f32>>,
    reply: EmbedResponse,
}

impl DiarWork {
    /// Cancelled, or nobody is waiting for the answer any more.
    fn is_dead(&self) -> bool {
        self.common.cancel.is_cancelled() || self.reply.is_closed()
    }
}

impl EmbedWork {
    /// Cancelled, or nobody is waiting for the answer any more.
    fn is_dead(&self) -> bool {
        self.common.cancel.is_cancelled() || self.reply.is_closed()
    }
}

enum Work {
    Diar(DiarWork),
    Embed(EmbedWork),
    Live(LiveWork),
}

impl Work {
    fn id(&self) -> u64 {
        match self {
            Self::Diar(w) => w.common.id,
            Self::Embed(w) => w.common.id,
            Self::Live(w) => w.common.id,
        }
    }

    /// The queue slot it holds: a live unit counts against the embed queue (one live
    /// diarizer keeps at most one unit waiting).
    fn kind(&self) -> Kind {
        match self {
            Self::Diar(_) => Kind::Diar,
            Self::Embed(_) | Self::Live(_) => Kind::Embed,
        }
    }
}

struct Inner {
    queue: ClassQueue<Work>,
    pending_diar: AtomicUsize,
    pending_embed: AtomicUsize,
    next_id: AtomicU64,
    stop: CancellationToken,
    cfg: RunnerConfig,
    metrics: Arc<EngineMetrics>,
    caps: DiarCapabilities,
    /// The runner live units go to instead of this one's queue ([`Runner::with_live_runner`]).
    live: OnceLock<RunnerHandle>,
}

/// Removes a queued work when its waiter goes away, so a cancelled job frees its queue slot at
/// once. A work that has already been taken by the runner is not in the queue: nothing happens.
struct QueuedGuard<'a> {
    inner: &'a Inner,
    id: u64,
    kind: Kind,
}

#[derive(Clone, Copy)]
enum Kind {
    Diar,
    Embed,
}

impl Drop for QueuedGuard<'_> {
    fn drop(&mut self) {
        if let Some(q) = self.inner.queue.remove_where(|q| q.item.id() == self.id) {
            self.inner.release_slot(self.kind);
            self.inner.publish_depth(q.class);
        }
    }
}

impl Inner {
    fn counter(&self, kind: Kind) -> &AtomicUsize {
        match kind {
            Kind::Diar => &self.pending_diar,
            Kind::Embed => &self.pending_embed,
        }
    }

    fn limit(&self, kind: Kind) -> usize {
        match kind {
            Kind::Diar => self.cfg.diar_queue_size,
            Kind::Embed => self.cfg.embed_queue_size,
        }
    }

    /// Takes a slot of `kind`, or `None` when its queue is full.
    fn take_slot(&self, kind: Kind) -> Option<()> {
        let limit = self.limit(kind);
        self.counter(kind)
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |n| {
                (n < limit).then_some(n + 1)
            })
            .ok()
            .map(|_| ())
    }

    fn release_slot(&self, kind: Kind) {
        self.counter(kind).fetch_sub(1, Ordering::AcqRel);
    }

    fn publish_depth(&self, class: Class) {
        self.metrics
            .model_pending
            .get_or_create(&ModelClassLabels {
                model: MODEL,
                class,
            })
            .set(i64::try_from(self.queue.depth(class)).unwrap_or(i64::MAX));
    }

    fn push(
        &self,
        kind: Kind,
        ctx: &JobCtx,
        cost: AudioSeconds,
        work: Work,
    ) -> Result<(), DiarError> {
        if self.stop.is_cancelled() {
            return Err(DiarError::RunnerStopped);
        }
        self.take_slot(kind)
            .ok_or(DiarError::QueueFull(ctx.class))?;
        match self.queue.try_push(ctx.class, ctx.fairness, cost, work) {
            Ok(()) => {
                self.publish_depth(ctx.class);
                Ok(())
            }
            Err(full) => {
                self.release_slot(kind);
                Err(DiarError::QueueFull(full.class))
            }
        }
    }

    fn common(&self, ctx: &JobCtx) -> Common {
        Common {
            id: self.next_id.fetch_add(1, Ordering::Relaxed),
            cancel: ctx.cancel.clone(),
            hold: ctx.defer_release(),
            meter: Arc::clone(&ctx.meter),
        }
    }
}

/// Submits work to the runner. Cheap to clone.
#[derive(Clone)]
pub struct RunnerHandle {
    inner: Arc<Inner>,
}

impl std::fmt::Debug for RunnerHandle {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RunnerHandle").finish_non_exhaustive()
    }
}

impl RunnerHandle {
    /// What the loaded models are.
    #[must_use]
    pub fn capabilities(&self) -> &DiarCapabilities {
        &self.inner.caps
    }

    /// Diarizes one recording. Dropping the future (a cancelled job) removes the work from the
    /// queue if it is still there.
    ///
    /// # Errors
    ///
    /// [`DiarError::QueueFull`] when the diarization queue is full; the unit's own failure
    /// otherwise.
    pub async fn diarize(&self, ctx: &JobCtx, req: DiarRequest) -> Result<Diarization, DiarError> {
        let inner = &*self.inner;
        let cost = AudioSeconds(req.audio.samples().len() as f64 / SAMPLE_RATE);
        let (reply, rx) = oneshot::channel();
        let common = inner.common(ctx);
        let id = common.id;
        let work = Work::Diar(DiarWork {
            common,
            audio: req.audio,
            file_id: req.file_id,
            opts: req.opts,
            reply,
        });
        inner.push(Kind::Diar, ctx, cost, work)?;
        let _guard = QueuedGuard {
            inner,
            id,
            kind: Kind::Diar,
        };
        tokio::select! {
            biased;
            () = ctx.cancel.cancelled() => Err(DiarError::Cancelled),
            r = rx => r.unwrap_or(Err(DiarError::RunnerStopped)),
        }
    }

    /// Embeds prepared windows (each already cut by the window rule); one result per window.
    /// The runner may run them in one unit with windows of other requests.
    ///
    /// # Errors
    ///
    /// [`DiarError::QueueFull`] when the embed queue is full; [`DiarError::Cancelled`] and
    /// [`DiarError::RunnerStopped`] when the work does not run.
    pub async fn embed(
        &self,
        ctx: &JobCtx,
        windows: Vec<Vec<f32>>,
    ) -> Result<Vec<Result<Vector, DiarError>>, DiarError> {
        let inner = &*self.inner;
        let samples: usize = windows.iter().map(Vec::len).sum();
        let cost = AudioSeconds(samples as f64 / SAMPLE_RATE);
        let (reply, rx) = oneshot::channel();
        let common = inner.common(ctx);
        let id = common.id;
        let work = Work::Embed(EmbedWork {
            common,
            windows,
            reply,
        });
        inner.push(Kind::Embed, ctx, cost, work)?;
        let _guard = QueuedGuard {
            inner,
            id,
            kind: Kind::Embed,
        };
        tokio::select! {
            biased;
            () = ctx.cancel.cancelled() => Err(DiarError::Cancelled),
            r = rx => r.map_err(|_| DiarError::RunnerStopped),
        }
    }
}

/// The running thread; keep it to stop the runner.
pub struct Runner {
    handle: RunnerHandle,
    thread: Option<JoinHandle<()>>,
    /// Sent once by the thread when it has freed the backend, so a drop can bound its wait.
    done: Mutex<Receiver<()>>,
    live: Option<Box<Runner>>,
}

impl std::fmt::Debug for Runner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Runner")
            .field("live", &self.live.is_some())
            .finish_non_exhaustive()
    }
}

/// How long dropping a runner waits for its unit in flight (the compose stop grace period,
/// 30 s); past it the thread is left to end on its own.
const DROP_DRAIN: Duration = Duration::from_secs(30);

impl Drop for Runner {
    /// A runner that is dropped stops taking work and waits for its thread, so the models (and
    /// the CUDA state under them) are freed on the dropping thread before the drop returns. A
    /// detached thread still freeing them while the process exits raced the CUDA libraries' own
    /// exit handlers. The wait is bounded by `DROP_DRAIN`; [`Runner::shutdown`] does the same
    /// without blocking a runtime thread.
    fn drop(&mut self) {
        self.handle.inner.stop.cancel();
        let Some(thread) = self.thread.take() else {
            return;
        };
        let waited = self
            .done
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .recv_timeout(DROP_DRAIN);
        match waited {
            Ok(()) | Err(RecvTimeoutError::Disconnected) => {
                if thread.join().is_err() {
                    tracing::warn!("the model runner thread ended abnormally");
                }
            }
            Err(RecvTimeoutError::Timeout) => {
                tracing::warn!("the model runner did not stop within its drop bound");
            }
        }
    }
}

impl Runner {
    /// Starts the thread that owns `backend`.
    ///
    /// # Errors
    ///
    /// [`DiarError::Load`] when the thread cannot be started.
    pub fn spawn<B: DiarBackend>(
        backend: B,
        cfg: RunnerConfig,
        metrics: Arc<EngineMetrics>,
        latch: FaultLatch,
        rt: Handle,
    ) -> Result<Self, DiarError> {
        let caps = backend.capabilities().clone();
        let inner = Arc::new(Inner {
            queue: ClassQueue::new(&QueueConfig::new(
                cfg.diar_queue_size + cfg.embed_queue_size,
                cfg.backfill_min_share,
            )),
            pending_diar: AtomicUsize::new(0),
            pending_embed: AtomicUsize::new(0),
            next_id: AtomicU64::new(1),
            stop: CancellationToken::new(),
            cfg,
            metrics,
            caps,
            live: OnceLock::new(),
        });
        let state = Loop {
            finisher: backend.finisher(),
            pool: FinishPool::new(inner.cfg.finish_workers, inner.cfg.finish_capacity),
            backend,
            inner: Arc::clone(&inner),
            transfer: TransferMeter::new(Arc::clone(&inner.metrics)),
            latch,
            rt,
            faulted: false,
        };
        let (done_tx, done) = mpsc::sync_channel(1);
        let thread = std::thread::Builder::new()
            .name("ot-diar-runner".into())
            .spawn(move || {
                state.run();
                let _ = done_tx.send(());
            })
            .map_err(|e| DiarError::Load(format!("cannot start the model runner thread: {e}")))?;
        Ok(Self {
            handle: RunnerHandle { inner },
            thread: Some(thread),
            done: Mutex::new(done),
            live: None,
        })
    }

    /// Hands every live unit (`segment`, `embed_masked`) to `live`, a runner over a second copy
    /// of the models, and keeps it running as long as this one (module docs, "Live before
    /// batch"). A runner that already has one keeps it and stops `live`.
    #[must_use]
    pub fn with_live_runner(mut self, live: Self) -> Self {
        if self.handle.inner.live.set(live.handle()).is_ok() {
            self.live = Some(Box::new(live));
        }
        self
    }

    /// A handle to submit work.
    #[must_use]
    pub fn handle(&self) -> RunnerHandle {
        self.handle.clone()
    }

    /// Stops taking work, fails what is queued, waits for the unit in flight and the clustering
    /// in progress, and joins the thread.
    pub async fn shutdown(mut self) {
        if let Some(live) = self.live.take() {
            Box::pin(live.shutdown()).await;
        }
        self.handle.inner.stop.cancel();
        let Some(thread) = self.thread.take() else {
            return;
        };
        if !matches!(
            tokio::task::spawn_blocking(move || thread.join()).await,
            Ok(Ok(()))
        ) {
            tracing::warn!("the model runner thread ended abnormally");
        }
    }
}

/// A fixed set of CPU threads behind a bounded channel: `submit` blocks while the channel is
/// full, which is how a slow clustering stage pushes back on the GPU thread.
struct FinishPool {
    tx: Option<SyncSender<Box<dyn FnOnce() + Send>>>,
    threads: Vec<JoinHandle<()>>,
}

impl FinishPool {
    fn new(workers: usize, capacity: usize) -> Self {
        let (tx, rx) = mpsc::sync_channel::<Box<dyn FnOnce() + Send>>(capacity.max(1));
        let rx = Arc::new(Mutex::new(rx));
        let threads = (0..workers.max(1))
            .filter_map(|i| {
                let rx = Arc::clone(&rx);
                std::thread::Builder::new()
                    .name(format!("ot-diar-cluster-{i}"))
                    .spawn(move || {
                        loop {
                            let job = rx.lock().unwrap_or_else(PoisonError::into_inner).recv();
                            match job {
                                Ok(job) => job(),
                                Err(_) => break,
                            }
                        }
                    })
                    .ok()
            })
            .collect();
        Self {
            tx: Some(tx),
            threads,
        }
    }

    /// Queues `job`; false when the pool has stopped.
    fn submit(&self, job: Box<dyn FnOnce() + Send>) -> bool {
        self.tx.as_ref().is_some_and(|tx| tx.send(job).is_ok())
    }
}

impl Drop for FinishPool {
    fn drop(&mut self) {
        self.tx = None;
        for t in self.threads.drain(..) {
            let _ = t.join();
        }
    }
}

struct Loop<B: DiarBackend> {
    backend: B,
    finisher: Arc<dyn Finisher<B::Inference>>,
    pool: FinishPool,
    inner: Arc<Inner>,
    transfer: TransferMeter,
    latch: FaultLatch,
    rt: Handle,
    faulted: bool,
}

impl<B: DiarBackend> Loop<B> {
    fn run(mut self) {
        self.inner.metrics.model_residency(MODEL.as_str(), true);
        let mut hold = LiveHold::new(self.inner.cfg.live_reserve, self.inner.cfg.live_follow_up);
        loop {
            let inner = Arc::clone(&self.inner);
            let wait = hold.wait(Instant::now());
            let head = self.rt.block_on(async {
                if let Some(wait) = wait {
                    let live = inner.queue.pop_where(|q| matches!(q.item, Work::Live(_)));
                    tokio::select! {
                        biased;
                        () = inner.stop.cancelled() => return None,
                        r = tokio::time::timeout(wait, live) => {
                            if let Ok(q) = r {
                                return Some(q);
                            }
                        }
                    }
                }
                tokio::select! {
                    biased;
                    () = inner.stop.cancelled() => None,
                    q = inner.queue.pop() => Some(q),
                }
            });
            let Some(head) = head else { break };
            hold.took(&head.item, Instant::now());
            self.take(&head);
            match head.item {
                Work::Diar(w) => self.diar_unit(head.class, head.enqueued_at.into_std(), w),
                Work::Embed(w) => self.embed_unit(w),
                Work::Live(w) => self.live_unit(w),
            }
        }
        self.inner.metrics.model_residency(MODEL.as_str(), false);
        while let Some(q) = self.inner.queue.try_pop_where(|_| true) {
            self.take(&q);
            match q.item {
                Work::Diar(w) => {
                    let _ = w.reply.send(Err(DiarError::RunnerStopped));
                }
                Work::Embed(w) => {
                    let n = w.windows.len();
                    let _ = w
                        .reply
                        .send((0..n).map(|_| Err(DiarError::RunnerStopped)).collect());
                }
                Work::Live(w) => w.fail(&DiarError::RunnerStopped),
            }
        }
    }

    /// Bookkeeping when an item leaves the queue.
    fn take(&self, q: &Queued<Work>) {
        self.inner.release_slot(q.item.kind());
        self.inner.publish_depth(q.class);
        self.inner
            .metrics
            .model_queue_seconds
            .get_or_create(&ModelClassLabels {
                model: MODEL,
                class: q.class,
            })
            .observe(q.enqueued_at.elapsed().as_secs_f64());
    }

    fn outcome(&self, outcome: ModelOutcome) {
        self.inner
            .metrics
            .model_request
            .get_or_create(&ModelOutcomeLabels {
                model: MODEL,
                outcome,
            })
            .inc();
    }

    fn compute(&self, op: ModelOp, phase: ModelPhase, seconds: f64) {
        self.inner
            .metrics
            .model_compute_seconds
            .get_or_create(&ModelOpPhaseLabels {
                model: MODEL,
                op,
                phase,
            })
            .observe(seconds);
    }

    fn unit_counts(&self, op: ModelOp, size: usize) {
        let labels = ModelOpLabels { model: MODEL, op };
        let m = &self.inner.metrics;
        m.model_batch_size
            .get_or_create(&labels)
            .observe(size as f64);
        m.model_exec_count.get_or_create(&labels).inc();
        m.model_inference_count
            .get_or_create(&labels)
            .inc_by(size as u64);
    }

    /// Records a device fault: the latch trips and every later unit fails at once.
    fn note_fault<T>(&mut self, results: &[Result<T, DiarError>]) {
        if let Some(Err(e)) = results
            .iter()
            .find(|r| matches!(r, Err(e) if e.is_device_fault()))
        {
            self.faulted = true;
            self.latch.trip(e.to_string());
        }
    }

    /// Waits once for company when a unit is not full and the config allows a wait.
    fn wait_for_company(&self, delay: Duration) {
        if !delay.is_zero() {
            self.rt.block_on(tokio::time::sleep(delay));
        }
    }

    fn diar_unit(&mut self, class: Class, enqueued: Instant, head: DiarWork) {
        let mut unit = vec![(head, enqueued)];
        let max = self.inner.cfg.max_files_per_unit.max(1);
        if max > 1 {
            self.fill_diar(class, max, &mut unit);
            if unit.len() < max {
                self.wait_for_company(self.inner.cfg.diar_queue_delay);
                self.fill_diar(class, max, &mut unit);
            }
        }
        unit.retain(|(w, _)| !w.is_dead());
        if unit.is_empty() {
            return;
        }
        let started = Instant::now();
        let results = self.infer(&unit);
        let infer_s = started.elapsed().as_secs_f64();
        self.compute(ModelOp::Diarize, ModelPhase::Infer, infer_s);
        self.unit_counts(ModelOp::Diarize, unit.len());
        self.note_fault(&results);
        let per_file = infer_s / unit.len() as f64;
        for ((work, enqueued), result) in unit.into_iter().zip(results) {
            self.dispatch(work, enqueued, result, per_file);
        }
    }

    fn fill_diar(&self, class: Class, max: usize, unit: &mut Vec<(DiarWork, Instant)>) {
        while unit.len() < max {
            let Some(q) = self
                .inner
                .queue
                .try_pop_where(|q| q.class == class && matches!(q.item, Work::Diar(_)))
            else {
                break;
            };
            self.take(&q);
            if let Work::Diar(w) = q.item {
                unit.push((w, q.enqueued_at.into_std()));
            }
        }
    }

    /// Runs the GPU half for the unit; a unit of several files that fails is re-run file by
    /// file (speakrs' own queue does the same).
    fn infer(&mut self, unit: &[(DiarWork, Instant)]) -> Vec<Result<B::Inference, DiarError>> {
        if self.faulted {
            return unit.iter().map(|_| Err(self.fault_error())).collect();
        }
        let inputs: Vec<DiarInput<'_>> = unit
            .iter()
            .map(|(w, _)| DiarInput {
                audio: w.audio.samples(),
                file_id: &w.file_id,
            })
            .collect();
        let mut results = guarded(|| self.backend.infer(&inputs), inputs.len());
        if inputs.len() > 1 {
            for (i, slot) in results.iter_mut().enumerate() {
                if matches!(slot, Err(e) if !e.is_device_fault()) {
                    let one = guarded(|| self.backend.infer(&inputs[i..=i]), 1);
                    if let Some(r) = one.into_iter().next() {
                        *slot = r;
                    }
                }
            }
        }
        results
    }

    fn fault_error(&self) -> DiarError {
        DiarError::DeviceFault("the device faulted earlier; the engine is restarting".into())
    }

    fn dispatch(
        &self,
        work: DiarWork,
        enqueued: Instant,
        result: Result<B::Inference, DiarError>,
        infer_s: f64,
    ) {
        let DiarWork {
            common,
            audio,
            opts,
            reply,
            ..
        } = work;
        if common.cancel.is_cancelled() || reply.is_closed() {
            self.outcome(ModelOutcome::Cancelled);
            return;
        }
        let samples = audio.samples().len();
        let inference = match result {
            Ok(i) => i,
            Err(e) => {
                self.outcome(ModelOutcome::Failure);
                let _ = reply.send(Err(e));
                return;
            }
        };
        self.upstream_transfer(&common.meter, samples);
        let queued = enqueued.elapsed().as_secs_f64() - infer_s;
        let finisher = Arc::clone(&self.finisher);
        let metrics = Arc::clone(&self.inner.metrics);
        let job = move || {
            let _hold = common.hold;
            if common.cancel.is_cancelled() || reply.is_closed() {
                return;
            }
            let started = Instant::now();
            let mut out = finisher.finish(inference, opts);
            let cluster = started.elapsed().as_secs_f64();
            metrics
                .model_compute_seconds
                .get_or_create(&ModelOpPhaseLabels {
                    model: MODEL,
                    op: ModelOp::Diarize,
                    phase: ModelPhase::Output,
                })
                .observe(cluster);
            let outcome = if out.is_ok() {
                ModelOutcome::Success
            } else {
                ModelOutcome::Failure
            };
            metrics
                .model_request
                .get_or_create(&ModelOutcomeLabels {
                    model: MODEL,
                    outcome,
                })
                .inc();
            if let Ok(d) = &mut out {
                d.timings = DiarTimings {
                    queued: queued.max(0.0),
                    infer: infer_s,
                    cluster,
                };
            }
            let _ = reply.send(out);
        };
        if !self.pool.submit(Box::new(job)) {
            tracing::error!("the clustering pool stopped; a result was dropped");
        }
    }

    fn upstream_transfer(&self, meter: &JobMeter, samples: usize) {
        let caps = &self.inner.caps;
        let t = h2d::estimate(
            samples,
            Geometry {
                step_samples: caps.step_samples,
                batch_windows: caps.batch_windows,
            },
        );
        let copies = t.copies.max(1);
        for _ in 0..copies {
            self.transfer.h2d(
                Some(meter),
                Transfer {
                    kind: TransferKind::Pcm,
                    bytes: t.bytes() / copies,
                    mem: HostMemory::Upstream,
                    stage: StageName::Diarization,
                },
            );
        }
    }

    fn embed_unit(&mut self, head: EmbedWork) {
        let max = self.inner.cfg.max_windows_per_unit.max(1);
        let mut works = vec![head];
        let mut total = works[0].windows.len();
        self.fill_embed(max, &mut works, &mut total);
        if total < max {
            self.wait_for_company(self.inner.cfg.embed_queue_delay);
            self.fill_embed(max, &mut works, &mut total);
        }
        works.retain(|w| !w.is_dead());
        if works.is_empty() {
            return;
        }
        let windows: Vec<&[f32]> = works
            .iter()
            .flat_map(|w| w.windows.iter().map(Vec::as_slice))
            .collect();
        let n = windows.len();
        let started = Instant::now();
        let results = if self.faulted {
            (0..n).map(|_| Err(self.fault_error())).collect()
        } else {
            guarded(|| self.backend.embed(&windows), n)
        };
        let infer_s = started.elapsed().as_secs_f64();
        self.compute(ModelOp::Embed, ModelPhase::Infer, infer_s);
        self.unit_counts(ModelOp::Embed, n);
        self.note_fault(&results);
        let mut results = results.into_iter();
        for w in works {
            let EmbedWork {
                common,
                windows,
                reply,
            } = w;
            let mine: Vec<_> = results.by_ref().take(windows.len()).collect();
            let bytes: usize = windows.iter().map(|x| x.len() * 4).sum();
            self.transfer.h2d(
                Some(&common.meter),
                Transfer {
                    kind: TransferKind::Pcm,
                    bytes: bytes as u64,
                    mem: HostMemory::Upstream,
                    stage: StageName::Embed,
                },
            );
            let outcome = if common.cancel.is_cancelled() {
                ModelOutcome::Cancelled
            } else if mine.iter().all(Result::is_ok) {
                ModelOutcome::Success
            } else {
                ModelOutcome::Failure
            };
            self.outcome(outcome);
            let _ = reply.send(mine);
            drop(common.hold);
        }
    }

    fn fill_embed(&self, max: usize, works: &mut Vec<EmbedWork>, total: &mut usize) {
        while *total < max {
            let room = max - *total;
            let Some(q) = self
                .inner
                .queue
                .try_pop_where(|q| matches!(&q.item, Work::Embed(e) if e.windows.len() <= room))
            else {
                break;
            };
            self.take(&q);
            if let Work::Embed(w) = q.item {
                *total += w.windows.len();
                works.push(w);
            }
        }
    }
}

/// Calls the backend and turns a panic into a device fault: a panic in the middle of a CUDA
/// call leaves the context in an unknown state, so the engine restarts rather than continues.
fn guarded<T>(
    call: impl FnOnce() -> Vec<Result<T, DiarError>>,
    n: usize,
) -> Vec<Result<T, DiarError>> {
    match std::panic::catch_unwind(AssertUnwindSafe(call)) {
        Ok(v) if v.len() == n => v,
        Ok(v) => {
            let msg = format!("the backend returned {} results for {n} inputs", v.len());
            (0..n)
                .map(|_| Err(DiarError::Inference(msg.clone())))
                .collect()
        }
        Err(_) => (0..n)
            .map(|_| Err(DiarError::DeviceFault("the model call panicked".into())))
            .collect(),
    }
}
