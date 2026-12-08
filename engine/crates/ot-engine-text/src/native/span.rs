//! GLiNER's span model in the engine (lane RF-E4): registered once per card like every text
//! encoder ([`super::encoder`]), so it gets the same lifecycle.
//!
//! - **Leases.** Its weights (the FP32 mode's 4 bytes a value, [`Placement::span_precision`])
//!   are leased from the governor before they are read; its activations live in the card's
//!   shared arena, whose size counts it ([`Placement::plan`]); the span head's own buffers
//!   are its workspace lease ([`Placement::span_workspace`]).
//! - **Lazy load, class-ordered and idle eviction** come from the registry, as for the
//!   encoders: nothing loads before the first call; the set's admission class orders its
//!   eviction; `text.idle_evict_s` unloads it.
//! - **Dynamic batching.** One runner thread per model over a [`BatcherCore`]: calls (each a
//!   [`SpanBatch`] of one `predict_entities` call's texts) wait at most
//!   `text.max_queue_delay_us` for others with the same length bucket (the longest row), and
//!   run as one span batch; each call gets its own rows back.
//!
//! [`SpanModel`] is a [`SpanRunner`], so [`crate::gliner::GlinerModel::on`] puts GLiNER's text
//! side around it.

use std::path::PathBuf;
use std::sync::mpsc::{self, SyncSender};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_encoder::export::{ExportOptions, describe_encoder, export_encoder};
use ot_encoder::graph::{LENGTH_BUCKETS, length_bucket};
use ot_encoder::manifest::{Manifest, WeightDtype};
use ot_encoder::runner::footprint_at;
use ot_encoder::span;
use ot_encoder::span::{SpanBackend, SpanBatch, SpanScores};
use ot_engine_core::{AudioSeconds, Class, EngineError, FairnessKey, RejectReason};
use ot_engine_gpu::batcher::{Batch, BatcherCore, Submission};
use ot_engine_gpu::runner::{ModelRunner, RunnerHandle, SubmitError};
use ot_engine_gpu::{
    IdleReaper, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelRegistry, ModelSpec,
    Residency, RunError, UnitError, WorkGuard,
};

use super::encoder::{EncoderPool, EncoderSpec, ExecCtx, NativeError, acquire, label, unit_error};
use super::metrics::{BatchFacts, ModelMetrics};
use super::placement::Placement;
use crate::gliner::SpanRunner;

/// A loaded span model, as the registry holds it.
struct LoadedSpan(Box<dyn SpanBackend>);

impl LoadedModel for LoadedSpan {
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

/// The registry's adapter of one span set.
struct SpanLoader {
    dir: PathBuf,
    options: ExportOptions,
    weights_bytes: u64,
    workspace_bytes: u64,
    placement: Arc<dyn Placement>,
}

impl ModelLoader for SpanLoader {
    fn weights_bytes(&self) -> u64 {
        self.weights_bytes
    }

    /// The span head's buffers at the model's largest pass (the arena is leased once).
    fn workspace_bytes(&self, _class: u32) -> u64 {
        self.workspace_bytes
    }

    /// The shared arena, on the card's first text load.
    fn load_bytes(&self) -> u64 {
        self.placement.load_bytes()
    }

    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        let exported = export_encoder(&self.dir, &self.options)
            .map_err(|e| LoadError::Failed(format!("{}: {e}", self.dir.display())))?;
        let backend = self.placement.open_span(&exported).map_err(|e| match e {
            e if e.is_out_of_memory() => LoadError::OutOfMemory,
            other => LoadError::Failed(other.to_string()),
        })?;
        Ok(Arc::new(LoadedSpan(backend)))
    }

    fn unload(&self, model: Arc<dyn LoadedModel>) {
        drop(model);
    }
}

/// One queued call.
struct Job {
    batch: SpanBatch,
    since: Instant,
    reply: SyncSender<Result<Vec<SpanScores>, EngineError>>,
    work: WorkGuard,
}

impl Job {
    /// Hands the caller its answer after releasing the model's work count, so a caller that
    /// wakes on the answer never finds its own finished call still holding the model against
    /// eviction.
    fn answer(self, result: Result<Vec<SpanScores>, EngineError>) {
        let Self { reply, work, .. } = self;
        drop(work);
        let _ = reply.send(result);
    }
}

impl EncoderPool {
    /// Registers the span set `spec` (lazy: nothing loads until the first call) and starts its
    /// runner.
    ///
    /// # Errors
    ///
    /// As [`EncoderPool::add`]; a set without a span head is a [`NativeError::Model`].
    pub fn add_span(&self, spec: &EncoderSpec) -> Result<SpanModel, NativeError> {
        let model_err = |reason: String| NativeError::Model {
            set: spec.set.clone(),
            reason,
        };
        // FP32 out of the export: a backend that runs FP16 rounds at upload.
        let options = ExportOptions {
            dtype: WeightDtype::F32,
            repository: Some(spec.info.id.clone()),
            revision: Some(spec.info.revision.clone()),
            license: spec.license.clone(),
        };
        let manifest =
            describe_encoder(&spec.dir, &options).map_err(|e| model_err(e.to_string()))?;
        span::span_head(&manifest).map_err(|e| model_err(e.to_string()))?;
        let fp = footprint_at(&manifest, self.placement.span_precision())
            .map_err(|e| model_err(e.to_string()))?;
        self.placement.plan(fp.arena);
        let id = ModelId::new(&spec.set);
        let loader = SpanLoader {
            dir: spec.dir.clone(),
            options,
            weights_bytes: fp.weights_bytes,
            workspace_bytes: self.placement.span_workspace(&manifest),
            placement: Arc::clone(&self.placement),
        };
        self.registry.register_as(
            ModelSpec {
                id: id.clone(),
                residency: Residency::Lazy,
                loader: Arc::new(loader),
            },
            spec.class,
        )?;
        let core = BatcherCore::new(self.batcher_config(), self.governor.class_cap(&id));
        let ctx = ExecCtx {
            id: id.clone(),
            registry: self.registry.clone(),
            placement: Arc::clone(&self.placement),
            metrics: ModelMetrics::new(Arc::clone(&self.metrics), label(&spec.set)),
        };
        let thread_err = |source| NativeError::Thread {
            set: spec.set.clone(),
            source,
        };
        let reaper = self.reaper().map_err(thread_err)?;
        let runner = ModelRunner::spawn(
            id.clone(),
            core,
            self.registry.live_gate(),
            Arc::clone(&self.clock),
            move |batch| execute(&ctx, batch),
        )
        .map_err(thread_err)?;
        Ok(SpanModel {
            id,
            manifest,
            registry: self.registry.clone(),
            handle: runner.handle(),
            runner: Mutex::new(Some(runner)),
            metrics: ModelMetrics::new(Arc::clone(&self.metrics), label(&spec.set)),
            _reaper: reaper,
        })
    }
}

/// A registered span model: what [`crate::gliner::GlinerModel`] runs its rows on.
pub struct SpanModel {
    id: ModelId,
    manifest: Manifest,
    registry: ModelRegistry,
    handle: RunnerHandle<Job, usize>,
    runner: Mutex<Option<ModelRunner<Job, usize>>>,
    metrics: ModelMetrics,
    _reaper: Option<Arc<IdleReaper>>,
}

impl std::fmt::Debug for SpanModel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpanModel")
            .field("id", &self.id)
            .finish_non_exhaustive()
    }
}

/// How long dropping a [`SpanModel`] waits for its runner to finish what is queued.
const SHUTDOWN: Duration = Duration::from_secs(30);

impl Drop for SpanModel {
    /// Stops the runner after it ran what is queued and waits for its thread (at most
    /// 30 s), so the thread never outlives its owner holding the card's model: a
    /// detached thread still freeing CUDA memory while the process exits crashed the GPU parity
    /// leg (SIGSEGV at exit).
    fn drop(&mut self) {
        let runner = self
            .runner
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(runner) = runner
            && let Err(e) = runner.shutdown(SHUTDOWN)
        {
            tracing::warn!(model = %self.id, error = %e, "the span model's runner did not stop");
        }
    }
}

impl SpanRunner for SpanModel {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    /// Queues `batch` in `class` with the calls of the same length bucket and waits for its
    /// rows. Blocking.
    fn scores(&self, class: Class, batch: SpanBatch) -> Result<Vec<SpanScores>, EngineError> {
        let bucket =
            length_bucket(batch.longest()).unwrap_or(LENGTH_BUCKETS[LENGTH_BUCKETS.len() - 1]);
        let tokens: usize = batch.tokens().lengths().iter().sum();
        let work = self.registry.work(&self.id).map_err(EngineError::from)?;
        let (reply, answer) = mpsc::sync_channel(1);
        #[expect(
            clippy::cast_precision_loss,
            reason = "a call is a few thousand tokens"
        )]
        let cost = AudioSeconds(tokens as f64);
        let submitted = self.handle.submit(Submission {
            class,
            fairness: FairnessKey::default(),
            cost,
            key: bucket,
            item: Job {
                batch,
                since: Instant::now(),
                reply,
                work,
            },
        });
        match submitted {
            Ok(()) => {}
            Err(SubmitError::Busy(busy)) => {
                self.metrics.rejected();
                return Err(EngineError::ResourceExhausted {
                    reason: RejectReason::QueueFull,
                    retry_after: busy.retry_after,
                });
            }
            Err(_) => {
                return Err(EngineError::Unavailable(format!(
                    "the {} runner is stopping",
                    self.id
                )));
            }
        }
        answer
            .recv()
            .map_err(|_| EngineError::Internal(format!("the {} runner dropped a call", self.id)))?
    }
}

/// One batch on the runner thread: load, run the calls' rows as one span batch, hand each call
/// its rows.
fn execute(ctx: &ExecCtx, batch: Batch<Job, usize>) {
    let since = batch
        .items
        .iter()
        .map(|i| i.item.since)
        .min()
        .unwrap_or_else(Instant::now);
    let classes: Vec<(Class, Duration)> = batch.items.iter().map(|i| (i.class, i.queued)).collect();
    let jobs: Vec<Job> = batch.items.into_iter().map(|i| i.item).collect();
    let reply_all = |jobs: Vec<Job>, e: &EngineError| {
        for job in jobs {
            job.answer(Err(e.clone()));
        }
    };
    let handle = match acquire(ctx, since) {
        Ok(h) => h,
        Err(e) => {
            ctx.metrics.failed(jobs.len());
            return reply_all(jobs, &e);
        }
    };
    let rows: usize = jobs.iter().map(|j| j.batch.len()).sum();
    let started = Instant::now();
    let units = u32::try_from(jobs.len()).unwrap_or(u32::MAX);
    let ran: Result<Vec<SpanScores>, RunError<String>> =
        ctx.registry.run_unit(&handle, units, |model, _workspace| {
            let LoadedSpan(backend) = model
                .as_any()
                .downcast_ref::<LoadedSpan>()
                .ok_or_else(|| UnitError::Failed("not a span model".to_owned()))?;
            let pad = backend.manifest().dims.pad_token_id;
            let parts: Vec<&SpanBatch> = jobs.iter().map(|j| &j.batch).collect();
            let merged = SpanBatch::concat(&parts, pad).map_err(unit_error)?;
            backend.scores(&merged).map_err(unit_error)
        });
    drop(handle);
    ctx.placement.after_pass();
    let facts = BatchFacts {
        calls: &classes,
        rows,
        took: started.elapsed(),
    };
    match ran {
        Ok(scores) if scores.len() == rows => {
            ctx.metrics.batch(&facts, true);
            let mut scores = scores.into_iter();
            for job in jobs {
                let mine: Vec<SpanScores> = scores.by_ref().take(job.batch.len()).collect();
                job.answer(Ok(mine));
            }
        }
        Ok(scores) => {
            ctx.metrics.batch(&facts, false);
            let e = EngineError::Internal(format!(
                "{}: {} rows scored for {rows}",
                ctx.id,
                scores.len()
            ));
            reply_all(jobs, &e);
        }
        Err(e) => {
            ctx.metrics.batch(&facts, false);
            let e = match e {
                RunError::Registry(r) => EngineError::from(r),
                RunError::Failed(m) => EngineError::Internal(format!("{}: {m}", ctx.id)),
            };
            reply_all(jobs, &e);
        }
    }
}
