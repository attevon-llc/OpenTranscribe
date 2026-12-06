//! One encoder model shared by every call: registered once per card, loaded lazily, batched
//! dynamically by length bucket, evicted when idle.
//!
//! - **Once per card.** [`EncoderPool::add`] registers the model with the engine's
//!   [`ModelRegistry`] (wave-2 plan section 3.2): the registry leases its weights from the VRAM
//!   governor before it loads (`EncoderLoader`), keeps one copy, and evicts it by class and
//!   recency (plan section 6) when another model needs the room or it has been idle for
//!   `text.idle_evict_s`.
//! - **Dynamic batching.** Each model has one [`ModelRunner`] thread over a [`BatcherCore`]
//!   (Triton's dynamic batcher semantics): calls wait at most `text.max_queue_delay_us` for
//!   others and leave together, up to `text.max_batch` calls. The compatibility key is the
//!   **length bucket** of the call's longest row (`ot_encoder::graph::LENGTH_BUCKETS`), so a
//!   batch pads to one bucket and runs on the graphs of that bucket.
//! - **Classes.** A call enters the batcher in its admission class, so the batcher's class queue
//!   orders it as the lane did, and `ot_engine_model_queue_seconds{class}` is per class.
//!
//! The loaded model is any [`EncoderBackend`], opened by the pool's [`Placement`]: the CUDA
//! backend in the GPU images, the host reference in tests.

use std::path::PathBuf;
use std::sync::mpsc::{self, SyncSender};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_encoder::export::{ExportOptions, describe_encoder, export_encoder};
use ot_encoder::graph::{LENGTH_BUCKETS, length_bucket};
use ot_encoder::manifest::Manifest;
use ot_encoder::runner::footprint;
use ot_encoder::{EncoderBackend, EncoderError, Output, TokenBatch};
use ot_engine_core::metrics::{EngineMetrics, ModelLabel};
use ot_engine_core::{AudioSeconds, Class, EngineError, FairnessKey, RejectReason};
use ot_engine_gpu::batcher::{Batch, BatcherConfig, BatcherCore, Submission};
use ot_engine_gpu::runner::{Gate, ModelRunner, RunnerHandle, SubmitError};
use ot_engine_gpu::{
    Clock, EvictingGovernor, Lease, LoadError, LoadedModel, ModelHandle, ModelId, ModelLoader,
    ModelRegistry, ModelSpec, RegistryError, Residency, RunError, UnitError, WorkGuard,
};

use super::metrics::{BatchFacts, ModelMetrics};
use super::placement::Placement;
use crate::backend::ModelInfo;

/// How long a batch waiting for its model to load sleeps between asks, at most.
pub(super) const LOAD_POLL: Duration = Duration::from_millis(250);

/// Why a text model could not be registered.
#[derive(Debug, thiserror::Error)]
pub enum NativeError {
    /// The set's files do not describe a model this runtime runs.
    #[error("{set}: {reason}")]
    Model {
        /// The model set.
        set: String,
        /// What failed.
        reason: String,
    },
    /// The registry refused it (a duplicate id).
    #[error(transparent)]
    Registry(#[from] RegistryError),
    /// The batching settings are invalid.
    #[error("{0}")]
    Batching(String),
    /// The runner thread could not start.
    #[error("starting the runner of {set}: {source}")]
    Thread {
        /// The model set.
        set: String,
        /// The OS error.
        source: std::io::Error,
    },
}

/// A model set to serve.
#[derive(Debug, Clone)]
pub struct EncoderSpec {
    /// The set's name in the model manifest: the governor's and the metrics' model id.
    pub set: String,
    /// The id requests name (the Hugging Face repository) and the revision replies report.
    pub info: ModelInfo,
    /// The set's directory (`<models_dir>/<set dir>/<revision>`).
    pub dir: PathBuf,
    /// SPDX licence, recorded in the export's provenance.
    pub license: String,
    /// The admission class the model serves: its place in the eviction order.
    pub class: Class,
}

/// Dynamic batching and residency of every encoder (`[text]`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PoolSettings {
    /// Calls one pass may join.
    pub max_batch: u32,
    /// How long the oldest call waits for others.
    pub max_queue_delay: Duration,
    /// Calls each class may queue on one model.
    pub queue_size: usize,
    /// `admission.backfill_min_share`.
    pub backfill_min_share: f64,
    /// A model unused this long is unloaded (`text.idle_evict_s`); `None` keeps it until
    /// another model needs the room.
    pub idle_evict: Option<Duration>,
}

/// How often the idle reaper looks at the registry.
const REAP_EVERY: Duration = Duration::from_secs(30);

/// The thread that unloads idle models; it stops when the last model holding it is dropped.
pub(super) struct Reaper {
    stop: Mutex<Option<mpsc::Sender<()>>>,
}

impl Reaper {
    fn spawn(registry: ModelRegistry, idle: Duration) -> std::io::Result<Self> {
        let (stop, stopped) = mpsc::channel::<()>();
        std::thread::Builder::new()
            .name("ot-text-reaper".into())
            .spawn(move || {
                while let Err(mpsc::RecvTimeoutError::Timeout) =
                    stopped.recv_timeout(REAP_EVERY.min(idle))
                {
                    for id in registry.evict_idle(idle) {
                        tracing::info!(model = %id, idle_s = idle.as_secs(), "idle text model unloaded");
                    }
                }
            })?;
        Ok(Self {
            stop: Mutex::new(Some(stop)),
        })
    }
}

impl Drop for Reaper {
    fn drop(&mut self) {
        drop(
            self.stop
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .take(),
        );
    }
}

/// A loaded encoder, as the registry holds it.
struct LoadedEncoder(Box<dyn EncoderBackend>);

impl LoadedModel for LoadedEncoder {
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
}

/// The registry's adapter of one encoder set: leases are known before the weights are read.
struct EncoderLoader {
    dir: PathBuf,
    options: ExportOptions,
    weights_bytes: u64,
    placement: Arc<dyn Placement>,
}

impl ModelLoader for EncoderLoader {
    fn weights_bytes(&self) -> u64 {
        self.weights_bytes
    }

    /// Activations live in the shared arena, leased once by the placement.
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        let exported = export_encoder(&self.dir, &self.options)
            .map_err(|e| LoadError::Failed(format!("{}: {e}", self.dir.display())))?;
        let backend = self.placement.open(&exported).map_err(|e| match e {
            EncoderError::Device(m) if is_oom(&m) => LoadError::OutOfMemory,
            other => LoadError::Failed(other.to_string()),
        })?;
        Ok(Arc::new(LoadedEncoder(backend)))
    }

    fn unload(&self, model: Arc<dyn LoadedModel>) {
        drop(model);
    }
}

pub(super) fn is_oom(message: &str) -> bool {
    let m = message.to_ascii_lowercase();
    m.contains("out_of_memory") || m.contains("out of memory")
}

/// One queued call.
struct Job {
    rows: Vec<Vec<u32>>,
    types: Option<Vec<Vec<u32>>>,
    since: Instant,
    reply: SyncSender<Result<Output, EngineError>>,
    _work: WorkGuard,
}

/// What every runner of a pool shares.
#[derive(Clone)]
pub(super) struct ExecCtx {
    pub(super) id: ModelId,
    pub(super) registry: ModelRegistry,
    pub(super) placement: Arc<dyn Placement>,
    pub(super) metrics: ModelMetrics,
}

/// The encoders of one card: the registry they load through, the placement they open on.
pub struct EncoderPool {
    pub(super) registry: ModelRegistry,
    pub(super) governor: Arc<EvictingGovernor>,
    pub(super) placement: Arc<dyn Placement>,
    pub(super) clock: Arc<dyn Clock>,
    pub(super) batching: PoolSettings,
    pub(super) metrics: Arc<EngineMetrics>,
    reaper: Mutex<Option<Arc<Reaper>>>,
}

impl std::fmt::Debug for EncoderPool {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EncoderPool").finish_non_exhaustive()
    }
}

impl EncoderPool {
    /// A pool registering with `registry` (whose governor is `governor`) and opening on
    /// `placement`.
    #[must_use]
    pub fn new(
        registry: ModelRegistry,
        governor: Arc<EvictingGovernor>,
        placement: Arc<dyn Placement>,
        clock: Arc<dyn Clock>,
        (batching, metrics): (PoolSettings, Arc<EngineMetrics>),
    ) -> Self {
        Self {
            registry,
            governor,
            placement,
            clock,
            batching,
            metrics,
            reaper: Mutex::new(None),
        }
    }

    /// The idle reaper every model of the pool holds, started with the first model.
    pub(super) fn reaper(&self) -> Result<Option<Arc<Reaper>>, std::io::Error> {
        let Some(idle) = self.batching.idle_evict else {
            return Ok(None);
        };
        let mut slot = self.reaper.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(r) = slot.as_ref() {
            return Ok(Some(Arc::clone(r)));
        }
        let r = Arc::new(Reaper::spawn(self.registry.clone(), idle)?);
        *slot = Some(Arc::clone(&r));
        Ok(Some(r))
    }

    /// Where the pool's models run.
    #[must_use]
    pub fn placement(&self) -> &Arc<dyn Placement> {
        &self.placement
    }

    /// The registry the pool's models load through.
    #[must_use]
    pub fn registry(&self) -> &ModelRegistry {
        &self.registry
    }

    /// The dynamic batcher every model of the pool runs (`[text]`'s settings).
    pub(super) fn batcher_config(&self) -> BatcherConfig {
        BatcherConfig {
            preferred_batch_sizes: Vec::new(),
            max_batch: self.batching.max_batch,
            max_queue_delay: self.batching.max_queue_delay,
            max_queue_size: self.batching.queue_size,
            live_open_max_batch: self.batching.max_batch,
            backfill_min_share: self.batching.backfill_min_share,
        }
    }

    /// Registers `spec` (lazy: nothing loads until the first call) and starts its runner.
    ///
    /// # Errors
    ///
    /// [`NativeError`] when the set's JSON files do not describe a supported model, the id is
    /// registered twice, the batching settings are invalid or the thread cannot start.
    pub fn add(&self, spec: &EncoderSpec) -> Result<EncoderModel, NativeError> {
        let model_err = |reason: String| NativeError::Model {
            set: spec.set.clone(),
            reason,
        };
        let options = ExportOptions {
            dtype: self.placement.dtype(),
            repository: Some(spec.info.id.clone()),
            revision: Some(spec.info.revision.clone()),
            license: spec.license.clone(),
        };
        let manifest =
            describe_encoder(&spec.dir, &options).map_err(|e| model_err(e.to_string()))?;
        let fp = footprint(&manifest).map_err(|e| model_err(e.to_string()))?;
        self.placement.plan(fp.arena);
        let id = ModelId::new(&spec.set);
        let loader = EncoderLoader {
            dir: spec.dir.clone(),
            options,
            weights_bytes: fp.weights_bytes,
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
            Arc::new(Gate::default()),
            Arc::clone(&self.clock),
            move |batch| execute(&ctx, batch),
        )
        .map_err(thread_err)?;
        Ok(EncoderModel {
            id,
            info: spec.info.clone(),
            manifest,
            registry: self.registry.clone(),
            handle: runner.handle(),
            runner: Mutex::new(Some(runner)),
            metrics: ModelMetrics::new(Arc::clone(&self.metrics), label(&spec.set)),
            _reaper: reaper,
        })
    }
}

/// The metrics label of a set, if the core names it.
pub(super) fn label(set: &str) -> Option<ModelLabel> {
    ModelLabel::ALL.iter().copied().find(|l| l.as_str() == set)
}

/// A registered encoder: what the role adapters call.
pub struct EncoderModel {
    id: ModelId,
    info: ModelInfo,
    manifest: Manifest,
    registry: ModelRegistry,
    handle: RunnerHandle<Job, usize>,
    runner: Mutex<Option<ModelRunner<Job, usize>>>,
    metrics: ModelMetrics,
    _reaper: Option<Arc<Reaper>>,
}

impl std::fmt::Debug for EncoderModel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EncoderModel")
            .field("id", &self.id)
            .finish_non_exhaustive()
    }
}

impl Drop for EncoderModel {
    /// Stops the runner after it ran what is queued (its own drop drains, never waits here).
    fn drop(&mut self) {
        drop(
            self.runner
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .take(),
        );
    }
}

impl EncoderModel {
    /// The id requests name and the revision replies report.
    #[must_use]
    pub fn info(&self) -> &ModelInfo {
        &self.info
    }

    /// The model as described before loading: family, dimensions, head and row limit.
    #[must_use]
    pub fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    /// Runs one call's rows (already tokenized and truncated, no padding) in `class`, batched
    /// with whatever other calls are queued for the same length bucket. Blocking.
    ///
    /// # Errors
    ///
    /// `RESOURCE_EXHAUSTED` when the class is full or the model cannot be loaded in time,
    /// `UNAVAILABLE` when it fails to load, `INTERNAL` when the pass fails.
    pub fn run(
        &self,
        class: Class,
        rows: Vec<Vec<u32>>,
        types: Option<Vec<Vec<u32>>>,
    ) -> Result<Output, EngineError> {
        let longest = rows.iter().map(Vec::len).max().unwrap_or(1);
        let tokens: usize = rows.iter().map(Vec::len).sum();
        let bucket = length_bucket(longest).unwrap_or(LENGTH_BUCKETS[LENGTH_BUCKETS.len() - 1]);
        let work = self.registry.work(&self.id).map_err(EngineError::from)?;
        let (reply, answer) = mpsc::sync_channel(1);
        #[expect(
            clippy::cast_precision_loss,
            reason = "a call is at most 64 x 512 tokens"
        )]
        let cost = AudioSeconds(tokens as f64);
        let job = Job {
            rows,
            types,
            since: Instant::now(),
            reply,
            _work: work,
        };
        let submitted = self.handle.submit(Submission {
            class,
            fairness: FairnessKey::default(),
            cost,
            key: bucket,
            item: job,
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

/// The model, loading it if needed; a load that must wait for room sleeps and asks again until
/// the registry's `admission.load_wait_s` turns the wait into `RESOURCE_EXHAUSTED`.
pub(super) fn acquire(ctx: &ExecCtx, since: Instant) -> Result<ModelHandle, EngineError> {
    loop {
        match ctx.registry.acquire(&ctx.id, since) {
            Ok(handle) => return Ok(handle),
            Err(RegistryError::Wait { retry_after, .. }) => {
                std::thread::sleep(retry_after.min(LOAD_POLL));
            }
            Err(e) => return Err(e.into()),
        }
    }
}

pub(super) fn unit_error(e: EncoderError) -> UnitError<String> {
    match e {
        EncoderError::Device(m) if is_oom(&m) => UnitError::OutOfMemory,
        other => UnitError::Failed(other.to_string()),
    }
}

/// One batch on the runner thread: load, run one pass sequence, split the rows back per call.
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
            let _ = job.reply.send(Err(e.clone()));
        }
    };
    let handle = match acquire(ctx, since) {
        Ok(h) => h,
        Err(e) => {
            ctx.metrics.failed(jobs.len());
            return reply_all(jobs, &e);
        }
    };
    let rows: Vec<Vec<u32>> = jobs.iter().flat_map(|j| j.rows.iter().cloned()).collect();
    let types: Option<Vec<Vec<u32>>> = jobs
        .iter()
        .map(|j| j.types.clone())
        .collect::<Option<Vec<_>>>()
        .map(|t| t.into_iter().flatten().collect());
    let started = Instant::now();
    let units = u32::try_from(jobs.len()).unwrap_or(u32::MAX);
    let ran: Result<Output, RunError<String>> =
        ctx.registry.run_unit(&handle, units, |model, _workspace| {
            let LoadedEncoder(backend) = model
                .as_any()
                .downcast_ref::<LoadedEncoder>()
                .ok_or_else(|| UnitError::Failed("not an encoder".to_owned()))?;
            let pad = backend.manifest().dims.pad_token_id;
            let batch = TokenBatch::from_rows(&rows, types.as_deref(), pad).map_err(unit_error)?;
            backend.run(&batch).map_err(unit_error)
        });
    drop(handle);
    ctx.placement.after_pass();
    let facts = BatchFacts {
        calls: &classes,
        rows: rows.len(),
        took: started.elapsed(),
    };
    match ran {
        Ok(output) => {
            ctx.metrics.batch(&facts, true);
            let (mut row, mut token) = (0, 0);
            for job in jobs {
                let n = job.rows.len();
                let t: usize = job.rows.iter().map(Vec::len).sum();
                let _ = job.reply.send(Ok(slice(&output, (row, n), (token, t))));
                row += n;
                token += t;
            }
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

/// One call's part of a batch's output: rows `start..start + n`, or for a backbone's hidden
/// states its tokens `tokens.0..tokens.0 + tokens.1`.
fn slice(output: &Output, (start, n): (usize, usize), tokens: (usize, usize)) -> Output {
    let part = |values: &[f32], width: usize, (from, count): (usize, usize)| {
        values
            .get(from * width..(from + count) * width)
            .unwrap_or_default()
            .to_vec()
    };
    let rows = |values: &[f32], width: usize| part(values, width, (start, n));
    match output {
        Output::Scores {
            labels,
            logits,
            scores,
        } => Output::Scores {
            labels: labels.clone(),
            logits: rows(logits, labels.len()),
            scores: rows(scores, labels.len()),
        },
        Output::Embeddings { dim, values } => Output::Embeddings {
            dim: *dim,
            values: rows(values, *dim),
        },
        Output::Tokens { dim, values } => Output::Tokens {
            dim: *dim,
            values: part(values, *dim, tokens),
        },
        // Per position like hidden states; no text model has a CTC head (`Manifest::validate`).
        Output::Frames { vocab, logits } => Output::Frames {
            vocab: *vocab,
            logits: part(logits, *vocab, tokens),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_batch_output_is_split_back_per_call_in_order() {
        let out = Output::Scores {
            labels: vec!["a".into(), "b".into()],
            logits: vec![1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            scores: vec![0.1, 0.2, 0.3, 0.4, 0.5, 0.6],
        };
        assert_eq!(
            slice(&out, (1, 2), (0, 0)),
            Output::Scores {
                labels: vec!["a".into(), "b".into()],
                logits: vec![3.0, 4.0, 5.0, 6.0],
                scores: vec![0.3, 0.4, 0.5, 0.6],
            }
        );
        let emb = Output::Embeddings {
            dim: 3,
            values: (0..9).map(|v| v as f32).collect(),
        };
        assert_eq!(
            slice(&emb, (2, 1), (0, 0)),
            Output::Embeddings {
                dim: 3,
                values: vec![6.0, 7.0, 8.0],
            }
        );
    }

    #[test]
    fn an_out_of_memory_device_error_is_retried_as_such() {
        assert!(matches!(
            unit_error(EncoderError::Device("CUDA_ERROR_OUT_OF_MEMORY".into())),
            UnitError::OutOfMemory
        ));
        assert!(matches!(
            unit_error(EncoderError::Device("launch failed".into())),
            UnitError::Failed(_)
        ));
    }
}
