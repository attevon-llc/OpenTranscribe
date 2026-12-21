//! [`ParakeetBackend`]: one shared model per GPU behind [`AsrBackend`].
//!
//! The pieces, in the order a slice meets them:
//!
//! - [`SlicePlanner`] (the backend's `planner`) cuts the VAD stream into slices.
//! - [`Feed`] keeps each job's slices in its own backlog and queues at most
//!   `slices_in_flight_per_job` of them.
//! - The [`ModelRunner`] orders the queued slices by class, backfill share, fairness key and
//!   arrival (`max_batch = 1`: scriptrs' scheduler is the batcher that packs windows, the runner
//!   is the one place that decides whose slice goes next), taking only a class that has a free
//!   in-flight slot ([`Slots`]: live windows apart from batch slices, and batch shrunk to
//!   `live_open_slices_in_flight` while a live session is open).
//! - While a session is open each submission caps scriptrs' batch launches at
//!   `live_open_launch_windows` windows ([`LaunchCap`]), so a live window waits for a short launch.
//! - [`Executor`] takes the model from the [`ModelRegistry`] (loading it under the VRAM
//!   governor on first use, so every job shares one copy, its lease covering the weights and
//!   scriptrs' shape caches), reads the slice and submits it to scriptrs.
//! - Waiter threads collect tokens, build words, calibrate and send the window result.

use std::sync::atomic::AtomicU64;
use std::sync::mpsc::sync_channel;
use std::sync::{Arc, Mutex, PoisonError};
use std::thread::JoinHandle;
use std::time::Duration;

use ot_engine_core::JobCtx;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_gpu::batcher::{BatcherConfig, BatcherCore};
use ot_engine_gpu::runner::ModelRunner;
use ot_engine_gpu::{
    ClassCap, Group, Keep, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelRegistry,
    ModelSpec, Residency, SystemClock,
};

use crate::PcmRead;
use crate::backend::{AsrBackend, ModelHold, PcmSource, Submission, WindowPlanner};
use crate::descriptors::{LanguageSet, ModelDescriptor};
use crate::error::AsrError;
use crate::options::AsrOptions;
use crate::parakeet::config::ParakeetConfig;
use crate::parakeet::exec::{
    Dispatched, Executor, LaunchCap, LoadedParakeet, SliceMeter, Slots, wait_loop,
};
use crate::parakeet::rotation::{Feed, SliceJob};
use crate::parakeet::scheduler::SchedulerFactory;
use crate::parakeet::slices::SlicePlanner;
use crate::types::{AsrCapabilities, Family, Task, WindowSpec};

const MIB: u64 = 1 << 20;

/// How long dropping the backend waits for the runner to run what is queued (the compose stop
/// grace period, 30 s); past it the threads are left to end on their own.
const DROP_DRAIN: Duration = Duration::from_secs(30);

/// What the registry calls to place the model: one lease for everything the model holds while it
/// is on the card, and the factory that builds the scheduler.
struct ParakeetLoader {
    factory: Arc<dyn SchedulerFactory>,
    /// The profile's weights plus `scriptrs.cache_budget_mb`.
    resident_bytes: u64,
}

impl ModelLoader for ParakeetLoader {
    /// The weights and scriptrs' shape caches. The caches fill up to the budget whatever the batch
    /// and are freed only with the model ([`ModelLoader::unload`]), so they are part of its
    /// residency: as a per-unit workspace the registry gave them back on its books to make room
    /// for another model while the device still held them, and the next slice evicted that model
    /// to lease them again (the R6a run: Whisper loaded and unloaded "for workspace" 64 times).
    fn weights_bytes(&self) -> u64 {
        self.resident_bytes
    }

    /// The caches are leased with the weights; a slice needs nothing more.
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load(&self, weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        let scheduler = self.factory.start(weights)?;
        Ok(Arc::new(LoadedParakeet { scheduler }))
    }

    fn unload(&self, model: Arc<dyn LoadedModel>) {
        // Dropping the last handle stops scriptrs' threads and frees its caches.
        drop(model);
    }
}

/// What a Parakeet backend runs on besides its descriptor and configuration.
pub struct ParakeetDeps {
    /// The card's registry; the model is registered with it and loads through it.
    pub registry: ModelRegistry,
    /// Whether the model stays loaded.
    pub residency: Residency,
    /// Builds scriptrs' scheduler when the registry loads the model.
    pub factory: Arc<dyn SchedulerFactory>,
    /// Where each dispatched slice is counted ([`SliceMeter`]).
    pub metrics: Arc<EngineMetrics>,
}

impl std::fmt::Debug for ParakeetDeps {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ParakeetDeps")
            .field("residency", &self.residency)
            .finish_non_exhaustive()
    }
}

/// The Parakeet backend of one model (module docs).
pub struct ParakeetBackend {
    descriptor: ModelDescriptor,
    capabilities: AsrCapabilities,
    config: ParakeetConfig,
    feed: Arc<Feed>,
    /// The card's registry and the model's id in it, for [`AsrBackend::hold`].
    place: (ModelRegistry, ModelId),
    seams: Arc<AtomicU64>,
    runner: Mutex<Option<ModelRunner<crate::parakeet::rotation::Slice, ()>>>,
    waiters: Mutex<Vec<JoinHandle<()>>>,
}

impl std::fmt::Debug for ParakeetBackend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ParakeetBackend")
            .field("model", &self.descriptor.engine_id)
            .finish_non_exhaustive()
    }
}

fn config_error(e: impl std::fmt::Display) -> AsrError {
    AsrError::Unsupported(e.to_string())
}

impl ParakeetBackend {
    /// Registers the model with `deps.registry` (absent until the first slice, or until the
    /// caller loads it) and starts its runner and waiter threads. The weights load on the
    /// runner's thread, never here.
    ///
    /// # Errors
    ///
    /// [`AsrError::Unsupported`] for a descriptor that is not Parakeet or a configuration that
    /// breaks a rule; [`AsrError::Backend`] when a thread cannot start or the model id is
    /// already registered.
    pub fn start(
        descriptor: ModelDescriptor,
        config: ParakeetConfig,
        deps: ParakeetDeps,
    ) -> Result<Self, AsrError> {
        let ParakeetDeps {
            registry,
            residency,
            factory,
            metrics,
        } = deps;
        if descriptor.family != Family::Parakeet {
            return Err(config_error(format!(
                "{} is not a Parakeet model",
                descriptor.engine_id
            )));
        }
        config.validate().map_err(config_error)?;
        let model = ModelId::new(&descriptor.engine_id);
        let loader = ParakeetLoader {
            factory,
            resident_bytes: (config.weights_mb + u64::from(config.scheduler.cache_budget_mb)) * MIB,
        };
        // The Parakeet models are one exclusive group of recognition models: one on the card at a
        // time, and they yield first to every other model. On a Parakeet deployment the chosen one
        // is kept when idle and a streaming model never takes its room; until the deployment names
        // it (a job on its choice, a live token), the idle reaper gives it back like any lazy model
        // (`ModelRegistry::register_exclusive`, `Keep::Chosen`).
        registry
            .register_exclusive(
                ModelSpec {
                    id: model.clone(),
                    residency,
                    loader: Arc::new(loader),
                },
                ot_engine_core::Class::Bulk,
                Group::new("parakeet", Keep::Chosen),
            )
            .map_err(|e| AsrError::Backend(e.to_string()))?;
        let feed = Arc::new(Feed::new(
            registry.clone(),
            model.clone(),
            config.slices_in_flight_per_job,
        ));
        let live_gate = registry.live_gate();
        let place = (registry.clone(), model.clone());
        let slots = Slots::new(
            config.max_slices_in_flight,
            config.live_open_slices_in_flight,
            Arc::clone(&live_gate),
        );
        let (tx, rx) = sync_channel::<Dispatched>(waiter_count(&config));
        let exec = Executor {
            meter: SliceMeter::new(&descriptor.engine_id, metrics),
            registry,
            model: model.clone(),
            feed: Arc::clone(&feed),
            slots: Arc::clone(&slots),
            launch_cap: LaunchCap::new(config.live_open_launch_windows, Arc::clone(&live_gate)),
            waiters: tx,
        };
        let admits = Arc::clone(&slots);
        let runner = ModelRunner::spawn(
            model,
            BatcherCore::new(runner_batching(&config), ClassCap::default())
                .admitting(move |class| admits.admits(class)),
            live_gate,
            Arc::new(SystemClock),
            move |batch| exec.run(batch),
        )
        .map_err(|e| AsrError::Backend(format!("the model runner did not start: {e}")))?;
        let handle = runner.handle();
        slots.on_free(move || handle.wake());
        feed.attach(runner.handle());
        let waiters = spawn_waiters(&config, rx, &feed)?;
        let capabilities = AsrCapabilities {
            family: Family::Parakeet,
            languages: descriptor.languages.clone(),
            translate: false,
            vocabulary_boost: false,
            timestamp_grid_ms: descriptor.timestamp_grid_ms,
            max_window_s: config.slices.max_s as f32,
            cpu: false,
            cuda: true,
        };
        Ok(Self {
            descriptor,
            capabilities,
            config,
            feed,
            place,
            seams: Arc::default(),
            runner: Mutex::new(Some(runner)),
            waiters: Mutex::new(waiters),
        })
    }

    /// Stops the runner after it has run what is queued, then the waiters, waiting at most
    /// `timeout` for the runner.
    ///
    /// # Errors
    ///
    /// The runner's error when it does not stop in time.
    pub fn shutdown(&self, timeout: Duration) -> Result<(), AsrError> {
        let runner = self
            .runner
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(r) = runner {
            r.shutdown(timeout)
                .map_err(|e| AsrError::Backend(e.to_string()))?;
        }
        let waiters =
            std::mem::take(&mut *self.waiters.lock().unwrap_or_else(PoisonError::into_inner));
        for w in waiters {
            let _ = w.join();
        }
        Ok(())
    }

    fn accepts(&self, opts: &AsrOptions) -> Result<(), AsrError> {
        opts.validate()?;
        if opts.task == Task::Translate {
            return Err(AsrError::Unsupported(format!(
                "translate: {} only transcribes",
                self.descriptor.engine_id
            )));
        }
        if !language_served(&self.descriptor.languages, opts.language.as_deref()) {
            return Err(AsrError::Unsupported(format!(
                "language {:?} is not one of {}'s",
                opts.language, self.descriptor.engine_id
            )));
        }
        Ok(())
    }
}

/// Dropping the backend is [`ParakeetBackend::shutdown`]: the runner and the waiter threads are
/// joined on the dropping thread, so the registry handles they hold, and with the last of them the
/// scriptrs model and its CUDA state, are released before the drop returns. A detached runner
/// still tearing the model down while the process exits races the CUDA driver's own teardown (the
/// `asr_file` example crashed at exit 3 times in 37 runs that way).
impl Drop for ParakeetBackend {
    fn drop(&mut self) {
        // An error is a runner that did not stop in time: its threads end on their own.
        let _ = self.shutdown(DROP_DRAIN);
    }
}

/// Whether the model serves `language`; no language means scriptrs picks one inside the
/// model's allow-list.
fn language_served(set: &LanguageSet, language: Option<&str>) -> bool {
    match (language, set) {
        (None, _) => true,
        (Some(code), LanguageSet::Codes(codes)) => codes.iter().any(|c| c == code),
        (Some(_), LanguageSet::Named(_)) => false,
    }
}

/// The runner's batcher: one slice at a time, no waiting for a fuller batch.
fn runner_batching(c: &ParakeetConfig) -> BatcherConfig {
    BatcherConfig {
        preferred_batch_sizes: vec![1],
        max_batch: 1,
        max_queue_delay: Duration::ZERO,
        max_queue_size: c.max_queue_size as usize,
        live_open_max_batch: 1,
        backfill_min_share: c.backfill_min_share,
    }
}

/// One waiter per slot, batch and live: a live window's result never waits for a batch slice's
/// waiter.
fn waiter_count(c: &ParakeetConfig) -> usize {
    c.max_slices_in_flight as usize * 2
}

fn spawn_waiters(
    c: &ParakeetConfig,
    rx: std::sync::mpsc::Receiver<Dispatched>,
    feed: &Arc<Feed>,
) -> Result<Vec<JoinHandle<()>>, AsrError> {
    let rx = Arc::new(Mutex::new(rx));
    (0..waiter_count(c))
        .map(|i| {
            let (rx, feed) = (Arc::clone(&rx), Arc::clone(feed));
            std::thread::Builder::new()
                .name(format!("ot-parakeet-wait-{i}"))
                .spawn(move || wait_loop(&rx, &feed))
                .map_err(|e| AsrError::Backend(format!("a waiter thread did not start: {e}")))
        })
        .collect()
}

impl AsrBackend for ParakeetBackend {
    fn descriptor(&self) -> &ModelDescriptor {
        &self.descriptor
    }

    fn capabilities(&self) -> &AsrCapabilities {
        &self.capabilities
    }

    /// One unit of work counted against the model while the hold lives, so the registry keeps
    /// it on the card (a live session's hold between its windows).
    fn hold(&self) -> Result<Option<ModelHold>, AsrError> {
        let (registry, model) = &self.place;
        let work = registry
            .work(model)
            .map_err(|e| AsrError::Backend(e.to_string()))?;
        Ok(Some(Box::new(work)))
    }

    fn keep(&self) {
        let (registry, model) = &self.place;
        registry.keep(model);
    }

    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner> {
        Box::new(SlicePlanner::new(
            self.config.slices.for_request(&opts.vad),
            Arc::clone(&self.seams),
        ))
    }

    /// Parakeet reads each slice when it is dispatched, long after `submit` returns, so a
    /// borrowed reader is of no use: callers use [`AsrBackend::submit_shared`].
    fn submit(
        &self,
        _ctx: &JobCtx,
        _pcm: PcmSource<'_>,
        _opts: &AsrOptions,
        _work: Submission,
    ) -> Result<(), AsrError> {
        Err(AsrError::Unsupported(
            "Parakeet reads the spool while the slices run: submit with submit_shared".into(),
        ))
    }

    fn submit_shared(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn PcmRead>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.accepts(opts)?;
        if ctx.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        let Submission { windows, sink } = work;
        check_slices(&windows)?;
        let offset = self.descriptor.timing_offset_ms;
        let job = self
            .feed
            .job(ctx.id, || SliceJob::new(ctx.id, pcm, sink, ctx, offset));
        self.feed.submit(&job, windows);
        Ok(())
    }
}

/// Parakeet windows are single contiguous spans.
fn check_slices(windows: &[WindowSpec]) -> Result<(), AsrError> {
    match windows.iter().find(|w| w.spans.len() != 1) {
        Some(w) => Err(AsrError::Unsupported(format!(
            "window {}: a Parakeet slice is one span, not {}",
            w.index,
            w.spans.len()
        ))),
        None => Ok(()),
    }
}
