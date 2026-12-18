//! `JobRegistry`: submit, reattach, cancel, get, forget, and the bounded result cache.
//!
//! One job per `job_id` (the Celery task id):
//!
//! - **Submit** with a new id admits the job, queues it in the [`ClassQueue`] and spawns its
//!   driver. With an id that is queued or running it **attaches**: the caller gets `Accepted`
//!   (marked reattached) and the latest `Progress`, then live events. With an id that finished
//!   within `result_ttl` it gets the stored terminal event, unless that event is an error a
//!   retry may not get ([`EngineError::retryable`]): the client was told to try again, so the
//!   job runs again. Every attached client sees the one terminal event.
//! - The job's phase lives in a `tokio::sync::watch` channel, and `Done` is the last value ever
//!   sent: a subscriber cannot miss the terminal event, and an attach that races the finish
//!   either reads the live entry (and then `Done` through the channel) or the cached result.
//!   The attach-versus-finish race is therefore closed by construction; the multi-threaded
//!   test `attach_racing_finish_always_sees_one_terminal` exercises it.
//! - **Dispatch** is one task: it waits for room at the pipeline head
//!   ([`Pipeline::reserve`]), then pops the next job in queue order. A full pipeline therefore
//!   leaves jobs in the queue, where admission and cancellation still see them.
//! - **Cancel** fires the job's token. A queued job leaves the queue at once; a running job's
//!   stream ends with `Cancelled` at once and its budget follows the permit rules of
//!   [`crate::admission`].
//! - The result cache is bounded (`result_cache_max`, oldest finished first) and swept by one
//!   interval task.
//!
//! Spawned tasks are bounded: one dispatcher, one sweeper, one fault watcher, and one driver per
//! admitted job, and admitted jobs are bounded by the queue capacity plus what the pipeline's
//! bounded edges hold.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock, PoisonError};
use std::time::Duration;

use tokio::sync::{oneshot, watch};
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

use crate::admission::{Admission, Permit, RejectReason};
use crate::class::Class;
use crate::dag::{Pipeline, ReplyRx};
use crate::error::EngineError;
use crate::job::{JobCtx, JobId, JobSpec, Progress};
use crate::metrics::{ClassLabels, EngineMetrics, JobOutcome, OutcomeLabels, StageLabels};
use crate::queue::{ClassQueue, QueueConfig};
use crate::readiness::Readiness;
use crate::stage::StageName;

/// Registry sizing (from `[server]` and `[admission]`).
#[derive(Debug, Clone, PartialEq)]
pub struct RegistryConfig {
    /// The admission queue.
    pub queue: QueueConfig,
    /// How long a finished job's terminal event is kept (`server.result_ttl_s`).
    pub result_ttl: Duration,
    /// Most finished jobs kept (`server.result_cache_max`).
    pub result_cache_max: usize,
    /// How often expired results are swept.
    pub sweep_interval: Duration,
}

/// The shared engine parts a registry uses.
pub struct RegistryDeps {
    /// The admission controller jobs are charged against.
    pub admission: Admission,
    /// Readiness; a fault ends every live job with `UNAVAILABLE`.
    pub readiness: Readiness,
    /// The metrics registry.
    pub metrics: Arc<EngineMetrics>,
    /// Holders of per-file data that `Forget` must clear.
    pub forgetters: Vec<Arc<dyn Forgettable>>,
}

impl std::fmt::Debug for RegistryDeps {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RegistryDeps")
            .field("forgetters", &self.forgetters.len())
            .finish_non_exhaustive()
    }
}

/// How a job ended. Cheap to clone.
#[derive(Debug)]
pub enum Terminal<R> {
    /// The result.
    Result(Arc<R>),
    /// The job failed after `Accepted`.
    Error(EngineError),
    /// The job was cancelled.
    Cancelled,
}

impl<R> Clone for Terminal<R> {
    fn clone(&self) -> Self {
        match self {
            Self::Result(r) => Self::Result(Arc::clone(r)),
            Self::Error(e) => Self::Error(e.clone()),
            Self::Cancelled => Self::Cancelled,
        }
    }
}

impl<R> Terminal<R> {
    const fn outcome(&self) -> JobOutcome {
        match self {
            Self::Result(_) => JobOutcome::Succeeded,
            Self::Error(e) => e.outcome(),
            Self::Cancelled => JobOutcome::Cancelled,
        }
    }

    /// Whether the job ended with an error a later attempt may not get
    /// ([`EngineError::retryable`]): a resubmit of its id runs it again instead of replaying it.
    const fn asks_for_a_retry(&self) -> bool {
        matches!(self, Self::Error(e) if e.retryable())
    }
}

/// One event of a job's stream.
#[derive(Debug)]
pub enum JobEvent<R> {
    /// The job is in the engine.
    Accepted {
        /// Its position in its class queue at admission (0 when it started at once).
        queue_position: u32,
        /// True when this stream attached to an existing job.
        reattached: bool,
    },
    /// Progress inside a stage (lossy, at most one per second).
    Progress(Progress),
    /// The one terminal event.
    Terminal(Terminal<R>),
}

impl<R> Clone for JobEvent<R> {
    fn clone(&self) -> Self {
        match self {
            Self::Accepted {
                queue_position,
                reattached,
            } => Self::Accepted {
                queue_position: *queue_position,
                reattached: *reattached,
            },
            Self::Progress(p) => Self::Progress(*p),
            Self::Terminal(t) => Self::Terminal(t.clone()),
        }
    }
}

enum Phase<R> {
    Queued(u32),
    Running,
    Done(Terminal<R>),
}

/// Something besides the result cache that holds data of a file and must drop it on
/// `Forget` (the PCM spool registers here).
pub trait Forgettable: Send + Sync + 'static {
    /// Removes what is held for `file_ref`; returns how many files were removed.
    fn forget(&self, file_ref: uuid::Uuid) -> u32;

    /// How many files [`Forgettable::forget`] would remove for `file_ref`. Removes nothing.
    fn held(&self, file_ref: uuid::Uuid) -> u32;
}

/// What `Forget` removed.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct ForgetReport {
    /// Cached results dropped.
    pub results_dropped: u32,
    /// Spool and other files removed by the registered [`Forgettable`]s.
    pub files_removed: u32,
}

/// What the engine holds for some files; the read-only twin of [`ForgetReport`].
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct HoldingsReport {
    /// Cached results of finished jobs.
    pub results_held: u32,
    /// Files held by the registered [`Forgettable`]s.
    pub files_held: u32,
    /// Jobs queued or running: `forget` leaves them, and each caches a result when it ends.
    pub jobs_running: u32,
}

/// What a drain did.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DrainReport {
    /// Jobs still running at the drain deadline, ended with `UNAVAILABLE`.
    pub aborted: usize,
}

struct Live<R> {
    file_ref: uuid::Uuid,
    cancel: CancellationToken,
    abort: Arc<OnceLock<EngineError>>,
    phase: watch::Receiver<Phase<R>>,
    progress: watch::Receiver<Option<Progress>>,
}

impl<R> Live<R> {
    fn abort(&self, err: EngineError) {
        let _ = self.abort.set(err);
        self.cancel.cancel();
    }
}

struct Finished<R> {
    file_ref: uuid::Uuid,
    terminal: Terminal<R>,
    at: Instant,
}

struct Jobs<R> {
    live: HashMap<JobId, Live<R>>,
    finished: HashMap<JobId, Finished<R>>,
    order: VecDeque<JobId>,
}

struct Entry<In, R> {
    ctx: JobCtx,
    input: In,
    started: oneshot::Sender<ReplyRx<R>>,
}

struct Inner<In, R> {
    cfg: RegistryConfig,
    admission: Admission,
    queue: ClassQueue<Entry<In, R>>,
    jobs: Mutex<Jobs<R>>,
    live_count: watch::Sender<usize>,
    metrics: Arc<EngineMetrics>,
    forgetters: Vec<Arc<dyn Forgettable>>,
    tracker: TaskTracker,
    shutdown: CancellationToken,
}

impl<In: Send + 'static, R: Send + Sync + 'static> Inner<In, R> {
    fn jobs(&self) -> MutexGuard<'_, Jobs<R>> {
        self.jobs.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn publish_depths(&self) {
        for class in Class::ALL {
            let depth = i64::try_from(self.queue.depth(class)).unwrap_or(i64::MAX);
            self.metrics
                .queue_depth
                .get_or_create(&ClassLabels { class })
                .set(depth);
        }
    }

    fn finish(&self, id: JobId, phase: &watch::Sender<Phase<R>>, terminal: Terminal<R>) {
        self.metrics
            .jobs
            .get_or_create(&OutcomeLabels {
                outcome: terminal.outcome(),
            })
            .inc();
        let mut jobs = self.jobs();
        if let Some(live) = jobs.live.remove(&id) {
            jobs.finished.insert(
                id,
                Finished {
                    file_ref: live.file_ref,
                    terminal: terminal.clone(),
                    at: Instant::now(),
                },
            );
            jobs.order.push_back(id);
            while jobs.finished.len() > self.cfg.result_cache_max {
                let Some(old) = jobs.order.pop_front() else {
                    break;
                };
                jobs.finished.remove(&old);
            }
        }
        self.live_count.send_replace(jobs.live.len());
        drop(jobs);
        phase.send_replace(Phase::Done(terminal));
    }

    fn sweep(&self) {
        let now = Instant::now();
        let ttl = self.cfg.result_ttl;
        let mut jobs = self.jobs();
        while let Some(id) = jobs.order.front().copied() {
            match jobs.finished.get(&id) {
                Some(f) if now.saturating_duration_since(f.at) < ttl => break,
                Some(_) => {
                    jobs.finished.remove(&id);
                    jobs.order.pop_front();
                }
                None => {
                    jobs.order.pop_front();
                }
            }
        }
    }

    fn abort_all(&self, err: &EngineError) -> usize {
        let jobs = self.jobs();
        for live in jobs.live.values() {
            live.abort(err.clone());
        }
        jobs.live.len()
    }
}

struct Driver<R> {
    id: JobId,
    permit: Permit,
    cancel: CancellationToken,
    abort: Arc<OnceLock<EngineError>>,
    deadline: Instant,
    phase: watch::Sender<Phase<R>>,
    started: oneshot::Receiver<ReplyRx<R>>,
}

async fn drive<In: Send + 'static, R: Send + Sync + 'static>(
    inner: Arc<Inner<In, R>>,
    d: Driver<R>,
) {
    let Driver {
        id,
        permit,
        cancel,
        abort,
        deadline,
        phase,
        started,
    } = d;
    let run = async {
        let reply = started.await.map_err(|_| stopped())?;
        phase.send_replace(Phase::Running);
        reply.await.unwrap_or_else(|_| Err(stopped()))
    };
    let terminal = tokio::select! {
        biased;
        () = cancel.cancelled() => match abort.get() {
            None | Some(EngineError::Cancelled) => Terminal::Cancelled,
            Some(e) => Terminal::Error(e.clone()),
        },
        () = tokio::time::sleep_until(deadline) => {
            let _ = abort.set(EngineError::DeadlineExceeded);
            cancel.cancel();
            Terminal::Error(EngineError::DeadlineExceeded)
        }
        r = run => match r {
            Ok(out) => Terminal::Result(Arc::new(out)),
            Err(e) => Terminal::Error(e),
        },
    };
    if matches!(terminal, Terminal::Result(_)) {
        permit.mark_completed();
    } else {
        cancel.cancel();
        if inner.queue.remove_where(|q| q.item.ctx.id == id).is_some() {
            inner.publish_depths();
        }
    }
    drop(permit);
    inner.finish(id, &phase, terminal);
}

fn stopped() -> EngineError {
    EngineError::Unavailable("the pipeline stopped before the job finished".into())
}

async fn dispatch<In: Send + 'static, R: Send + Sync + 'static>(
    inner: Arc<Inner<In, R>>,
    pipeline: Pipeline<In, R>,
) {
    let queue_seconds = inner
        .metrics
        .stage_seconds
        .get_or_create(&StageLabels {
            stage: StageName::Queue,
        })
        .clone();
    loop {
        let slot = tokio::select! {
            () = inner.shutdown.cancelled() => break,
            s = pipeline.reserve() => match s { Some(s) => s, None => break },
        };
        let q = tokio::select! {
            () = inner.shutdown.cancelled() => break,
            q = inner.queue.pop() => q,
        };
        inner.publish_depths();
        let Entry {
            ctx,
            input,
            started,
        } = q.item;
        if ctx.cancel.is_cancelled() {
            continue;
        }
        let waited = q.enqueued_at.elapsed().as_secs_f64();
        queue_seconds.observe(waited);
        ctx.meter.add_stage(StageName::Queue, waited);
        let reply = slot.send(ctx, input);
        // The driver is gone only when the job already ended (deadline); its token is
        // cancelled, so the pipeline drops the envelope at the next stage boundary.
        let _ = started.send(reply);
    }
    pipeline.shutdown().await;
}

/// Reads one job's events. Ends after the terminal event.
pub struct Subscription<R> {
    accepted: Option<(u32, bool)>,
    state: SubState<R>,
}

impl<R> std::fmt::Debug for Subscription<R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Subscription")
            .field("accepted", &self.accepted)
            .finish_non_exhaustive()
    }
}

enum SubState<R> {
    Live {
        phase: watch::Receiver<Phase<R>>,
        progress: watch::Receiver<Option<Progress>>,
        progress_open: bool,
    },
    Finished(Option<Terminal<R>>),
    Done,
}

impl<R> Subscription<R> {
    fn live(live: &Live<R>, queue_position: u32, reattached: bool) -> Self {
        Self {
            accepted: Some((queue_position, reattached)),
            state: SubState::Live {
                phase: live.phase.clone(),
                progress: live.progress.clone(),
                progress_open: true,
            },
        }
    }

    const fn finished(terminal: Terminal<R>) -> Self {
        Self {
            accepted: None,
            state: SubState::Finished(Some(terminal)),
        }
    }

    /// The next event, or `None` after the terminal event.
    pub async fn next(&mut self) -> Option<JobEvent<R>> {
        if let Some((queue_position, reattached)) = self.accepted.take() {
            return Some(JobEvent::Accepted {
                queue_position,
                reattached,
            });
        }
        loop {
            let (phase, progress, progress_open) = match &mut self.state {
                SubState::Done => return None,
                SubState::Finished(t) => {
                    let t = t.take();
                    self.state = SubState::Done;
                    return t.map(JobEvent::Terminal);
                }
                SubState::Live {
                    phase,
                    progress,
                    progress_open,
                } => (phase, progress, progress_open),
            };
            let done = match &*phase.borrow_and_update() {
                Phase::Done(t) => Some(t.clone()),
                Phase::Queued(_) | Phase::Running => None,
            };
            if let Some(t) = done {
                self.state = SubState::Done;
                return Some(JobEvent::Terminal(t));
            }
            if *progress_open
                && progress.has_changed().unwrap_or(false)
                && let Some(p) = *progress.borrow_and_update()
            {
                return Some(JobEvent::Progress(p));
            }
            tokio::select! {
                r = phase.changed() => if r.is_err() {
                    self.state = SubState::Done;
                    return Some(JobEvent::Terminal(Terminal::Error(stopped())));
                },
                r = progress.changed(), if *progress_open => {
                    // `changed()` marks the value seen, so it is read here, not by the
                    // `has_changed()` check at the top of the loop.
                    if r.is_err() {
                        *progress_open = false;
                    } else if let Some(p) = *progress.borrow_and_update() {
                        return Some(JobEvent::Progress(p));
                    }
                },
            }
        }
    }
}

/// The job registry over one pipeline. Cheap to clone.
pub struct JobRegistry<In, R> {
    inner: Arc<Inner<In, R>>,
}

impl<In, R> std::fmt::Debug for JobRegistry<In, R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("JobRegistry").finish_non_exhaustive()
    }
}

impl<In, R> Clone for JobRegistry<In, R> {
    fn clone(&self) -> Self {
        Self {
            inner: Arc::clone(&self.inner),
        }
    }
}

impl<In: Send + 'static, R: Send + Sync + 'static> JobRegistry<In, R> {
    /// Starts the registry: its dispatcher over `pipeline`, the result sweeper, and the watcher
    /// that fails every job with `UNAVAILABLE` when `readiness` faults.
    #[must_use]
    pub fn start(cfg: RegistryConfig, deps: RegistryDeps, pipeline: Pipeline<In, R>) -> Self {
        let RegistryDeps {
            admission,
            readiness,
            metrics,
            forgetters,
        } = deps;
        let inner = Arc::new(Inner {
            queue: ClassQueue::new(&cfg.queue),
            cfg,
            admission,
            jobs: Mutex::new(Jobs {
                live: HashMap::new(),
                finished: HashMap::new(),
                order: VecDeque::new(),
            }),
            live_count: watch::Sender::new(0),
            metrics,
            forgetters,
            tracker: TaskTracker::new(),
            shutdown: CancellationToken::new(),
        });
        inner.tracker.spawn(dispatch(Arc::clone(&inner), pipeline));
        inner.tracker.spawn(sweeper(Arc::clone(&inner)));
        inner
            .tracker
            .spawn(fault_watcher(Arc::clone(&inner), readiness));
        Self { inner }
    }

    /// Submits a job, or attaches to the job with the same id.
    ///
    /// # Errors
    ///
    /// The admission refusal as an [`EngineError`]: `ResourceExhausted` (budget, device
    /// bytes, full queue) or `Unavailable` (not ready, draining).
    pub fn submit(&self, spec: JobSpec, input: In) -> Result<Subscription<R>, EngineError> {
        let inner = &self.inner;
        let mut jobs = inner.jobs();
        if let Some(live) = jobs.live.get(&spec.id) {
            let position = match &*live.phase.borrow() {
                Phase::Queued(p) => *p,
                Phase::Running | Phase::Done(_) => 0,
            };
            return Ok(Subscription::live(live, position, true));
        }
        if let Some(f) = jobs.finished.get(&spec.id) {
            if !f.terminal.asks_for_a_retry() {
                return Ok(Subscription::finished(f.terminal.clone()));
            }
            // The stored answer is "try again": replaying it would answer every retry of the
            // same id with it until `result_ttl` (the R6a run's endless refusals). Run it again.
            jobs.finished.remove(&spec.id);
            jobs.order.retain(|id| *id != spec.id);
        }
        let permit = inner.admission.try_admit(&spec)?;
        let cost = inner.admission.cost_of(&spec);
        let cancel = CancellationToken::new();
        let deadline = Instant::now() + spec.deadline;
        let (ctx, progress) = JobCtx::new(&spec, &permit, cancel.clone(), deadline);
        let position = u32::try_from(inner.queue.depth(spec.class)).unwrap_or(u32::MAX);
        let (phase_tx, phase) = watch::channel(Phase::Queued(position));
        let (started_tx, started) = oneshot::channel();
        let entry = Entry {
            ctx,
            input,
            started: started_tx,
        };
        let cost_s = crate::class::AudioSeconds(cost);
        if let Err(full) = inner
            .queue
            .try_push(spec.class, spec.fairness, cost_s, entry)
        {
            drop(full.item);
            drop(permit);
            inner.admission.record_rejection(RejectReason::QueueFull);
            return Err(inner
                .admission
                .rejection(RejectReason::QueueFull, cost)
                .into());
        }
        let abort = Arc::new(OnceLock::new());
        let live = Live {
            file_ref: spec.file_ref,
            cancel: cancel.clone(),
            abort: Arc::clone(&abort),
            phase,
            progress,
        };
        let sub = Subscription::live(&live, position, false);
        jobs.live.insert(spec.id, live);
        inner.live_count.send_replace(jobs.live.len());
        drop(jobs);
        inner.publish_depths();
        inner.tracker.spawn(drive(
            Arc::clone(inner),
            Driver {
                id: spec.id,
                permit,
                cancel,
                abort,
                deadline,
                phase: phase_tx,
                started,
            },
        ));
        Ok(sub)
    }

    /// Cancels a job. True when the job is known (running, queued or finished).
    pub fn cancel(&self, id: JobId) -> bool {
        let jobs = self.inner.jobs();
        if let Some(live) = jobs.live.get(&id) {
            live.abort(EngineError::Cancelled);
            return true;
        }
        jobs.finished.contains_key(&id)
    }

    /// The current event of a known job, without starting one: its terminal event, its
    /// latest progress, or `Accepted`. `None` for an unknown job.
    #[must_use]
    pub fn peek(&self, id: JobId) -> Option<JobEvent<R>> {
        let jobs = self.inner.jobs();
        if let Some(f) = jobs.finished.get(&id) {
            return Some(JobEvent::Terminal(f.terminal.clone()));
        }
        let live = jobs.live.get(&id)?;
        let event = match &*live.phase.borrow() {
            Phase::Done(t) => JobEvent::Terminal(t.clone()),
            Phase::Queued(p) => JobEvent::Accepted {
                queue_position: *p,
                reattached: true,
            },
            Phase::Running => match *live.progress.borrow() {
                Some(p) => JobEvent::Progress(p),
                None => JobEvent::Accepted {
                    queue_position: 0,
                    reattached: true,
                },
            },
        };
        Some(event)
    }

    /// Erasure: drops the cached results of `file_ref` and asks every registered
    /// [`Forgettable`] to remove its files.
    pub fn forget(&self, file_ref: uuid::Uuid) -> ForgetReport {
        let results_dropped = {
            let mut jobs = self.inner.jobs();
            let before = jobs.finished.len();
            jobs.finished.retain(|_, f| f.file_ref != file_ref);
            let finished = &jobs.finished;
            let order: VecDeque<JobId> = jobs
                .order
                .iter()
                .copied()
                .filter(|id| finished.contains_key(id))
                .collect();
            jobs.order = order;
            u32::try_from(before - jobs.finished.len()).unwrap_or(u32::MAX)
        };
        let files_removed = self
            .inner
            .forgetters
            .iter()
            .map(|f| f.forget(file_ref))
            .fold(0u32, u32::saturating_add);
        ForgetReport {
            results_dropped,
            files_removed,
        }
    }

    /// What is held for `file_refs`, summed; removes nothing.
    pub fn holdings(&self, file_refs: &HashSet<uuid::Uuid>) -> HoldingsReport {
        let (results_held, jobs_running) = {
            let jobs = self.inner.jobs();
            let count = |n: usize| u32::try_from(n).unwrap_or(u32::MAX);
            (
                count(
                    jobs.finished
                        .values()
                        .filter(|f| file_refs.contains(&f.file_ref))
                        .count(),
                ),
                count(
                    jobs.live
                        .values()
                        .filter(|l| file_refs.contains(&l.file_ref))
                        .count(),
                ),
            )
        };
        let files_held = file_refs
            .iter()
            .flat_map(|file_ref| self.inner.forgetters.iter().map(|f| f.held(*file_ref)))
            .fold(0u32, u32::saturating_add);
        HoldingsReport {
            results_held,
            files_held,
            jobs_running,
        }
    }

    /// Jobs queued per class.
    #[must_use]
    pub fn queue_depth(&self, class: Class) -> usize {
        self.inner.queue.depth(class)
    }

    /// Jobs admitted and not yet ended.
    #[must_use]
    pub fn live_jobs(&self) -> usize {
        *self.inner.live_count.borrow()
    }

    /// The admission controller this registry charges.
    #[must_use]
    pub fn admission(&self) -> &Admission {
        &self.inner.admission
    }

    /// Ends every live job with `err` (a fault, or the end of a drain).
    pub fn abort_all(&self, err: &EngineError) -> usize {
        self.inner.abort_all(err)
    }

    /// Waits up to `drain` for live jobs to end, then ends the rest with `UNAVAILABLE` and
    /// waits for their terminal events. The caller has already moved readiness to `Draining`,
    /// so admission refuses new work meanwhile.
    pub async fn drain(&self, drain: Duration) -> DrainReport {
        let mut rx = self.inner.live_count.subscribe();
        if tokio::time::timeout(drain, rx.wait_for(|n| *n == 0))
            .await
            .is_ok()
        {
            return DrainReport { aborted: 0 };
        }
        let aborted = self.abort_all(&EngineError::Unavailable(
            "the engine is shutting down; the drain period ended".into(),
        ));
        let _ = rx.wait_for(|n| *n == 0).await;
        DrainReport { aborted }
    }

    /// Stops the dispatcher, the sweeper and the fault watcher, closes the pipeline and waits
    /// for every task of the registry. Call after [`Self::drain`].
    pub async fn shutdown(&self) {
        self.inner.shutdown.cancel();
        self.inner.tracker.close();
        self.inner.tracker.wait().await;
    }
}

async fn sweeper<In: Send + 'static, R: Send + Sync + 'static>(inner: Arc<Inner<In, R>>) {
    let mut tick = tokio::time::interval(inner.cfg.sweep_interval);
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            () = inner.shutdown.cancelled() => return,
            _ = tick.tick() => inner.sweep(),
        }
    }
}

async fn fault_watcher<In: Send + 'static, R: Send + Sync + 'static>(
    inner: Arc<Inner<In, R>>,
    readiness: Readiness,
) {
    tokio::select! {
        () = inner.shutdown.cancelled() => {}
        reason = readiness.faulted() => {
            inner.abort_all(&EngineError::Unavailable(format!("the engine faulted: {reason}")));
        }
    }
}
