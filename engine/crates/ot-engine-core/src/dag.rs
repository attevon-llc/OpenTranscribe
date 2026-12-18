//! The pipelined stage DAG: stage workers joined by bounded edges.
//!
//! As in Triton's "Limit Memory Growth in Ensemble Models": each
//! edge is a bounded `tokio::sync::mpsc` channel. A worker takes an envelope, checks the job's
//! cancellation token, runs its stage and `send().await`s the output, so **a full edge blocks
//! the worker**, which stops taking input, back to the pipeline head and from there to the
//! admission queue. Nothing is buffered outside the channels: a pipeline holds at most
//! `Σ edge capacities + Σ workers` envelopes.
//!
//! Several workers share one receiver behind a `tokio::sync::Mutex` (the tokio docs' pattern
//! for many consumers of one `mpsc` channel). Per stage: `ot_engine_stage_seconds`,
//! `ot_engine_stage_inflight`. Per edge: `ot_engine_edge_depth` and
//! `ot_engine_edge_blocked_seconds_total` (time producers spent waiting for a slot).
//!
//! Dropping the [`Pipeline`] closes its head; workers drain and exit stage by stage.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/sync/mpsc/index.html> (bounded channels,
//! `Sender::reserve`, backpressure); `tokio_util::task::TaskTracker`.

use std::marker::PhantomData;
use std::sync::Arc;

use prometheus_client::metrics::counter::Counter;
use prometheus_client::metrics::gauge::Gauge;
use std::sync::atomic::AtomicU64;
use tokio::sync::{Mutex, mpsc, oneshot};
use tokio::time::Instant;
use tokio_util::task::TaskTracker;
use tracing::Instrument;

use crate::error::{EngineError, StageError};
use crate::job::JobCtx;
use crate::metrics::{EdgeEnd, EdgeLabels, EdgeName, EngineMetrics, StageLabels};
use crate::stage::{Stage, StageName};

/// Where a finished (or failed) job's output goes.
pub(crate) type ReplyTx<R> = oneshot::Sender<Result<R, StageError>>;
/// The receiving end of [`ReplyTx`].
pub(crate) type ReplyRx<R> = oneshot::Receiver<Result<R, StageError>>;

/// One job's item on an edge: its context, the payload, and where the result goes.
pub(crate) struct Envelope<T, R> {
    /// The job.
    pub ctx: JobCtx,
    /// What the next stage consumes.
    pub payload: T,
    reply: ReplyTx<R>,
}

impl<T, R> std::fmt::Debug for Envelope<T, R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Envelope").finish_non_exhaustive()
    }
}

impl<T, R> Envelope<T, R> {
    /// Ends the job with `result`. The context is dropped first, so the job's budget is not
    /// reported as deferred while the reply is in flight.
    fn finish(self, result: Result<R, StageError>) {
        let Self { ctx, reply, .. } = self;
        drop(ctx);
        // The receiver is gone when the job already ended (cancelled, deadline): nothing to do.
        let _ = reply.send(result);
    }
}

#[derive(Clone)]
struct EdgeMeter {
    depth: Gauge,
    blocked: Counter<f64, AtomicU64>,
}

impl EdgeMeter {
    fn new(metrics: &EngineMetrics, edge: EdgeName) -> Self {
        let labels = EdgeLabels { edge };
        Self {
            depth: metrics.edge_depth.get_or_create(&labels).clone(),
            blocked: metrics.edge_blocked_seconds.get_or_create(&labels).clone(),
        }
    }
}

struct EdgeTx<T, R> {
    tx: mpsc::Sender<Envelope<T, R>>,
    meter: EdgeMeter,
}

impl<T, R> EdgeTx<T, R> {
    /// Waits for a slot (timing the wait when the edge is full); `None` when the consumer is gone.
    async fn reserve(&self) -> Option<mpsc::Permit<'_, Envelope<T, R>>> {
        match self.tx.try_reserve() {
            Ok(p) => Some(p),
            Err(mpsc::error::TrySendError::Closed(())) => None,
            Err(mpsc::error::TrySendError::Full(())) => {
                let start = Instant::now();
                let p = self.tx.reserve().await.ok();
                self.meter.blocked.inc_by(start.elapsed().as_secs_f64());
                p
            }
        }
    }

    async fn send(&self, env: Envelope<T, R>) {
        match self.reserve().await {
            Some(p) => {
                p.send(env);
                self.meter.depth.inc();
            }
            None => env.finish(Err(EngineError::Unavailable(
                "the pipeline is stopping".into(),
            ))),
        }
    }
}

struct EdgeRx<T, R> {
    rx: Arc<Mutex<mpsc::Receiver<Envelope<T, R>>>>,
    meter: EdgeMeter,
}

impl<T, R> Clone for EdgeRx<T, R> {
    fn clone(&self) -> Self {
        Self {
            rx: Arc::clone(&self.rx),
            meter: self.meter.clone(),
        }
    }
}

impl<T, R> EdgeRx<T, R> {
    async fn recv(&self) -> Option<Envelope<T, R>> {
        let env = self.rx.lock().await.recv().await;
        if env.is_some() {
            self.meter.depth.dec();
        }
        env
    }
}

fn edge<T, R>(
    metrics: &EngineMetrics,
    name: EdgeName,
    capacity: usize,
) -> (EdgeTx<T, R>, EdgeRx<T, R>) {
    let (tx, rx) = mpsc::channel(capacity.max(1));
    let meter = EdgeMeter::new(metrics, name);
    (
        EdgeTx {
            tx,
            meter: meter.clone(),
        },
        EdgeRx {
            rx: Arc::new(Mutex::new(rx)),
            meter,
        },
    )
}

async fn worker<S: Stage, R: Send + 'static>(
    stage: Arc<S>,
    rx: EdgeRx<S::In, R>,
    tx: Arc<EdgeTx<S::Out, R>>,
    metrics: Arc<EngineMetrics>,
) {
    let name = stage.name();
    let timed = stage.timed();
    let labels = StageLabels { stage: name };
    let inflight = metrics.stage_inflight.get_or_create(&labels).clone();
    let seconds = metrics.stage_seconds.get_or_create(&labels).clone();
    while let Some(env) = rx.recv().await {
        let Envelope {
            ctx,
            payload,
            reply,
        } = env;
        if ctx.cancel.is_cancelled() {
            Envelope {
                ctx,
                payload,
                reply,
            }
            .finish(Err(EngineError::Cancelled));
            continue;
        }
        inflight.inc();
        let start = Instant::now();
        let result = tokio::select! {
            biased;
            () = ctx.cancel.cancelled() => Err(EngineError::Cancelled),
            r = stage.run(&ctx, payload).instrument(tracing::info_span!(
                parent: &ctx.span,
                "stage",
                stage = name.as_str(),
            )) => r,
        };
        let secs = start.elapsed().as_secs_f64();
        inflight.dec();
        seconds.observe(secs);
        if timed {
            ctx.meter.add_stage(name, secs);
        }
        match result {
            Ok(out) => {
                tx.send(Envelope {
                    ctx,
                    payload: out,
                    reply,
                })
                .await;
            }
            Err(e) => Envelope {
                ctx,
                payload: (),
                reply,
            }
            .finish(Err(e)),
        }
    }
}

async fn sink<R: Send + 'static>(rx: EdgeRx<R, R>) {
    while let Some(env) = rx.recv().await {
        let Envelope {
            ctx,
            payload,
            reply,
        } = env;
        Envelope {
            ctx,
            payload: (),
            reply,
        }
        .finish(Ok(payload));
    }
}

/// A running pipeline whose head takes `In` and whose jobs end with `R`.
pub struct Pipeline<In, R> {
    head: EdgeTx<In, R>,
    tracker: TaskTracker,
}

impl<In, R> std::fmt::Debug for Pipeline<In, R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Pipeline").finish_non_exhaustive()
    }
}

impl<In: Send + 'static, R: Send + 'static> Pipeline<In, R> {
    /// Starts a pipeline whose first stage is `stage`, fed by a head edge of `head_capacity`.
    pub fn builder<S>(
        metrics: Arc<EngineMetrics>,
        stage: S,
        workers: usize,
        head_capacity: usize,
    ) -> PipelineBuilder<In, S::Out, R>
    where
        S: Stage<In = In>,
    {
        let tracker = TaskTracker::new();
        let name = stage.name();
        let (head, rx) = edge(
            &metrics,
            EdgeName {
                from: StageName::Queue,
                to: EdgeEnd::Stage(name),
            },
            head_capacity,
        );
        PipelineBuilder {
            metrics,
            tracker,
            head,
            last: name,
            spawn_last: spawn_stage(stage, workers, rx),
            _marker: PhantomData,
        }
    }

    /// Waits for room at the head (timing the wait when it is full) and returns a slot that
    /// takes exactly one job. `None` when the pipeline is stopping.
    pub(crate) async fn reserve(&self) -> Option<HeadSlot<'_, In, R>> {
        let permit = self.head.reserve().await?;
        Some(HeadSlot {
            permit,
            depth: &self.head.meter.depth,
        })
    }

    /// Reserves a slot and submits one job (for callers that are not the job registry, e.g.
    /// the `Embed` RPC). `None` when the pipeline is stopping.
    pub async fn submit(&self, ctx: JobCtx, input: In) -> Option<ReplyRx<R>> {
        Some(self.reserve().await?.send(ctx, input))
    }

    /// Closes the head and waits until every worker has drained and exited.
    pub async fn shutdown(self) {
        let Self { head, tracker } = self;
        drop(head);
        tracker.close();
        tracker.wait().await;
    }
}

/// Room for one job at the head of a pipeline (an `mpsc` permit).
pub(crate) struct HeadSlot<'a, In, R> {
    permit: mpsc::Permit<'a, Envelope<In, R>>,
    depth: &'a Gauge,
}

impl<In, R> std::fmt::Debug for HeadSlot<'_, In, R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("HeadSlot").finish_non_exhaustive()
    }
}

impl<In, R> HeadSlot<'_, In, R> {
    /// Puts the job on the head edge and returns where its result arrives.
    pub(crate) fn send(self, ctx: JobCtx, input: In) -> ReplyRx<R> {
        let (reply, rx) = oneshot::channel();
        self.permit.send(Envelope {
            ctx,
            payload: input,
            reply,
        });
        self.depth.inc();
        rx
    }
}

type SpawnLast<Cur, R> = Box<dyn FnOnce(&TaskTracker, &Arc<EngineMetrics>, EdgeTx<Cur, R>) + Send>;

fn spawn_stage<S: Stage, R: Send + 'static>(
    stage: S,
    workers: usize,
    rx: EdgeRx<S::In, R>,
) -> SpawnLast<S::Out, R> {
    Box::new(move |tracker, metrics, tx| {
        let stage = Arc::new(stage);
        let tx = Arc::new(tx);
        for _ in 0..workers.max(1) {
            tracker.spawn(worker(
                Arc::clone(&stage),
                rx.clone(),
                Arc::clone(&tx),
                Arc::clone(metrics),
            ));
        }
    })
}

/// Builds a pipeline stage by stage; types chain from each stage's `Out` to the next's `In`.
pub struct PipelineBuilder<In, Cur, R> {
    metrics: Arc<EngineMetrics>,
    tracker: TaskTracker,
    head: EdgeTx<In, R>,
    last: StageName,
    spawn_last: SpawnLast<Cur, R>,
    _marker: PhantomData<fn() -> Cur>,
}

impl<In, Cur, R> std::fmt::Debug for PipelineBuilder<In, Cur, R> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PipelineBuilder").finish_non_exhaustive()
    }
}

impl<In: Send + 'static, Cur: Send + 'static, R: Send + 'static> PipelineBuilder<In, Cur, R> {
    /// Appends `stage` with `workers` workers, fed by an edge of `capacity` from the previous
    /// stage.
    #[must_use]
    pub fn then<S>(
        self,
        stage: S,
        workers: usize,
        capacity: usize,
    ) -> PipelineBuilder<In, S::Out, R>
    where
        S: Stage<In = Cur>,
    {
        let name = stage.name();
        let (tx, rx) = edge(
            &self.metrics,
            EdgeName {
                from: self.last,
                to: EdgeEnd::Stage(name),
            },
            capacity,
        );
        (self.spawn_last)(&self.tracker, &self.metrics, tx);
        PipelineBuilder {
            metrics: self.metrics,
            tracker: self.tracker,
            head: self.head,
            last: name,
            spawn_last: spawn_stage(stage, workers, rx),
            _marker: PhantomData,
        }
    }
}

impl<In: Send + 'static, R: Send + 'static> PipelineBuilder<In, R, R> {
    /// Ends the pipeline with an edge of `capacity` into the result sink, and starts it.
    #[must_use]
    pub fn finish(self, capacity: usize) -> Pipeline<In, R> {
        let (tx, rx) = edge(
            &self.metrics,
            EdgeName {
                from: self.last,
                to: EdgeEnd::Result,
            },
            capacity,
        );
        (self.spawn_last)(&self.tracker, &self.metrics, tx);
        self.tracker.spawn(sink(rx));
        Pipeline {
            head: self.head,
            tracker: self.tracker,
        }
    }
}
