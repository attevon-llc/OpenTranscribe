//! The model registry: which models are on the card, and the load / evict policy.
//!
//! - **One weight copy per model.** A model is [`ModelState::Absent`], `Loading`, `Ready` or
//!   `Evicting`; concurrency comes from batching, never from a second copy.
//! - **Everything that allocates holds a lease** from the [`EvictingGovernor`]: the weights
//!   while the model is resident, a workspace while a unit runs (cached on the model between
//!   units, so the next unit reuses it).
//! - **Sticky weights, elastic workspaces.** To make room the registry gives back idle cached
//!   workspaces first (least recently used), then the weights of a `Lazy` model with no queued
//!   or running work that has been idle for `registry.min_residency_s`. Never a model with work
//!   in flight, never a `Pinned` model.
//! - **Eviction order by class**: each model has the admission
//!   class it serves ([`ModelRegistry::register_as`]); weights of a lower class go first
//!   (backfill, then bulk, interactive, live), the least recently used first within a class.
//!   A model registered without one is `bulk`.
//! - **Idle eviction** ([`ModelRegistry::evict_idle`]): a lazy model unused for longer than the
//!   caller's idle limit gives its memory back without waiting for another load to need it.
//! - **Room for the whole load.** An adapter that leases more than its weights on its load (the
//!   shared encoder arena a card's first text model opens) says so ([`ModelLoader::load_bytes`]),
//!   and the registry makes room for weights and that together before it loads. A load the
//!   allocator still refuses (`LoadError::OutOfMemory`) evicts idle memory and is tried once
//!   more; after that the request waits like any other, so an out-of-memory load is a
//!   retryable answer, never a failure that sticks.
//! - **A smaller batch before a refusal.** A model that can be served at a smaller batch says
//!   so ([`ModelLoader::fit`], [`ModelLoader::min_weights_bytes`]): eviction gives back what it
//!   can toward its largest size, the model is leased the largest batch that then fits (logged
//!   with the figures), and it is refused only when its smallest batch can never fit.
//! - **Health** ([`ModelRegistry::health`]): each model's state and the last load that did not
//!   succeed, cleared by the next one that does.
//! - **A load waits instead of thrashing.** A model to evict that is still inside its minimum
//!   residency is evicted only once the waiting request has waited more than twice the
//!   measured load time of the model it needs, or `admission.load_wait_s` (a model that has
//!   never loaded has no measured time): a load is never refused for memory an idle model
//!   holds. Past the wait, with nothing idle to evict, the answer is `RESOURCE_EXHAUSTED` with
//!   a retry hint.
//! - **OOM is handled once** ([`ModelRegistry::run_unit`]): the model's batch-class cap shrinks,
//!   idle memory is evicted and the unit is retried once; a second OOM fails that unit alone.
//! - **Load order** (`registry.load_order`): a model listed earlier never loads after one listed
//!   later, which is how "Parakeet loads last" (S7's workaround for scriptrs' caches sizing
//!   themselves from free memory) is enforced.
//!
//! Work is counted with [`WorkGuard`]s: a batcher holds one per queued item, and a
//! [`ModelHandle`] holds one while a unit runs. The registry's calls block (a load runs the
//! adapter's loader on the calling thread), so they belong on a model runner thread or the
//! blocking pool, never on a tokio worker.
//!
//! Triton's model control has the same split of "what is loaded" from "what is scheduled"
//! (`docs/user_guide/model_management.md`); its explicit mode does not evict, so the eviction
//! policy here is the engine's own.

mod health;
mod policy;
mod reaper;

use std::any::Any;
use std::collections::BTreeMap;
use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};
use std::time::{Duration, Instant};

use ot_engine_config::{EngineConfig, Residency as CfgResidency};
use ot_engine_core::{Class, EngineError, RejectReason};

use crate::clock::Clock;
use crate::governor::{
    EvictReason, EvictingGovernor, Governor, Lease, MIB, ModelId, Pressure, Residency, Room,
};

pub use health::{FailureReason, LoadFailure, ModelHealth};
pub use reaper::IdleReaper;

/// Where a model is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ModelState {
    /// Not on the card.
    Absent,
    /// Its loader is running.
    Loading,
    /// On the card and serving.
    Ready,
    /// Being unloaded.
    Evicting,
}

/// A model on the card, as its adapter loaded it. The adapter downcasts it in its executor.
pub trait LoadedModel: Send + Sync + 'static {
    /// The adapter's own type, for downcasting.
    fn as_any(&self) -> &dyn Any;
}

/// Why a load failed.
#[derive(Debug, Clone, thiserror::Error)]
#[non_exhaustive]
pub enum LoadError {
    /// The allocator ran out of device memory.
    #[error("out of device memory while loading")]
    OutOfMemory,
    /// Anything else: missing files, a bad revision, a driver error.
    #[error("{0}")]
    Failed(String),
}

/// The lease a model is loaded in ([`ModelLoader::fit`]): its bytes, and the batch it serves at
/// that size when it has more than one size.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Fit {
    /// Bytes to lease.
    pub bytes: u64,
    /// The batch the model is built for in them; `None` for a model of one size.
    pub batch: Option<u32>,
}

/// What a model adapter (Parakeet, the CTranslate2 bridge, later `ot-whisper`) implements so
/// the registry can place it.
pub trait ModelLoader: Send + Sync {
    /// Device bytes the weights take: the profile's `models.<id>.vram.weights_mb`. For a model
    /// that can be served at a smaller batch ([`Self::fit`]) this is its largest size.
    fn weights_bytes(&self) -> u64;
    /// The least device bytes the model can be served in: its smallest batch. By default its
    /// one size, [`Self::weights_bytes`].
    fn min_weights_bytes(&self) -> u64 {
        self.weights_bytes()
    }
    /// The largest lease the model can be served in within `room` bytes, from
    /// [`Self::min_weights_bytes`] up to [`Self::weights_bytes`]; `None` when not even the
    /// smallest fits. The registry leases it and [`Self::load`] receives that lease, so the
    /// adapter builds the batch this answer named. By default the one size or nothing.
    fn fit(&self, room: u64) -> Option<Fit> {
        let bytes = self.weights_bytes();
        (bytes <= room).then_some(Fit { bytes, batch: None })
    }
    /// Device bytes a unit of `class` items needs beyond the weights.
    fn workspace_bytes(&self, class: u32) -> u64;
    /// Device bytes the next [`Self::load`] leases from the governor itself beyond the weights
    /// (a shared arena opened on a card's first load); 0 when it leases nothing more. The
    /// registry makes room for them before it loads.
    fn load_bytes(&self) -> u64 {
        0
    }
    /// Load the weights into memory covered by `weights`. Blocking.
    ///
    /// # Errors
    ///
    /// The load failed; nothing stays allocated.
    fn load(&self, weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError>;
    /// Free everything the model holds. Called only when no work is in flight.
    fn unload(&self, model: Arc<dyn LoadedModel>);
}

/// A model to register.
#[derive(Clone)]
pub struct ModelSpec {
    /// Its config key.
    pub id: ModelId,
    /// Pinned (loaded at start, never evicted) or lazy.
    pub residency: Residency,
    /// The adapter.
    pub loader: Arc<dyn ModelLoader>,
}

impl fmt::Debug for ModelSpec {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ModelSpec")
            .field("id", &self.id)
            .field("residency", &self.residency)
            .finish_non_exhaustive()
    }
}

/// The registry's settings, from `[registry]` and `admission.load_wait_s`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RegistrySettings {
    /// `registry.min_residency_s`: a lazy model stays at least this long after its last use.
    pub min_residency: Duration,
    /// `admission.load_wait_s`: how long a request may wait for its model.
    pub load_wait: Duration,
    /// `registry.load_order`: models that must load in this order.
    pub load_order: Vec<ModelId>,
}

impl RegistrySettings {
    /// The settings of a loaded configuration.
    pub fn from_config(cfg: &EngineConfig) -> Self {
        Self {
            min_residency: Duration::from_secs(cfg.registry.min_residency_s),
            load_wait: Duration::from_secs(cfg.admission.load_wait_s),
            load_order: cfg
                .registry
                .load_order
                .iter()
                .map(|id| ModelId::new(id))
                .collect(),
        }
    }
}

/// The governor's residency for a configured one.
pub fn residency(r: CfgResidency) -> Residency {
    match r {
        CfgResidency::Pinned => Residency::Pinned,
        CfgResidency::Lazy => Residency::Lazy,
    }
}

/// Why the registry could not serve a request.
#[derive(Debug, Clone, thiserror::Error)]
#[non_exhaustive]
pub enum RegistryError {
    /// No model with this id is registered.
    #[error("model {0} is not registered")]
    Unknown(ModelId),
    /// A model with this id is already registered.
    #[error("model {0} is registered twice")]
    Duplicate(ModelId),
    /// The model cannot load yet; ask again after the hint.
    #[error("model {model} is waiting for device memory; retry after {retry_after:?}")]
    Wait {
        /// The model asked for.
        model: ModelId,
        /// When asking again may succeed.
        retry_after: Duration,
    },
    /// The request waited `admission.load_wait_s` for its model.
    #[error("model {model} could not be loaded within admission.load_wait_s: {room}")]
    ResourceExhausted {
        /// The model asked for.
        model: ModelId,
        /// When a retry may succeed.
        retry_after: Duration,
        /// The books when it gave up.
        room: Room,
    },
    /// The model cannot be held under this budget, whatever else is evicted: waiting would not
    /// help, only a bigger `gpu.vram_budget_mb` or fewer pinned models would.
    #[error("model {model} can never be loaded under this VRAM budget: {room}")]
    NoRoom {
        /// The model asked for.
        model: ModelId,
        /// The books.
        room: Room,
    },
    /// `registry.load_order` forbids loading this model while a later one is pinned on the card.
    #[error("registry.load_order puts {model} before {loaded_after}, which is pinned and loaded")]
    LoadOrder {
        /// The model asked for.
        model: ModelId,
        /// The pinned model listed after it.
        loaded_after: ModelId,
    },
    /// The model is loading, unloading, pinned, or has queued or running work, so it stays.
    #[error("model {0} is loading, pinned or in use")]
    InUse(ModelId),
    /// The adapter's loader failed.
    #[error("loading {model}: {error}")]
    Load {
        /// The model.
        model: ModelId,
        /// What failed.
        error: LoadError,
    },
    /// No workspace for a unit of `class` items, even after eviction: the batcher forms
    /// smaller batches from now on (the cap is already lowered).
    #[error("no workspace for a {class}-item unit of {model}; batch class cap is now {class_cap}")]
    Shrink {
        /// The model.
        model: ModelId,
        /// The unit size that did not fit.
        class: u32,
        /// The cap after the shrink.
        class_cap: u32,
    },
    /// The unit ran out of device memory twice; only this unit fails, and it may be retried.
    #[error("a {class}-item unit of {model} ran out of device memory twice")]
    UnitOutOfMemory {
        /// The model.
        model: ModelId,
        /// The unit size.
        class: u32,
    },
}

impl From<RegistryError> for EngineError {
    fn from(e: RegistryError) -> Self {
        match e {
            RegistryError::Wait { retry_after, .. }
            | RegistryError::ResourceExhausted { retry_after, .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after,
            },
            RegistryError::NoRoom { .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: policy::NO_ROOM_RETRY,
            },
            RegistryError::Shrink { .. } => Self::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after: policy::MIN_RETRY,
            },
            RegistryError::LoadOrder { .. } | RegistryError::InUse(_) => {
                Self::FailedPrecondition(e.to_string())
            }
            RegistryError::Load { .. } | RegistryError::UnitOutOfMemory { .. } => {
                Self::Unavailable(e.to_string())
            }
            RegistryError::Unknown(_) | RegistryError::Duplicate(_) => {
                Self::Internal(e.to_string())
            }
        }
    }
}

/// How a unit failed, as its executor reports it to [`ModelRegistry::run_unit`].
#[derive(Debug)]
pub enum UnitError<E> {
    /// An allocation inside the unit failed (rule 5 applies).
    OutOfMemory,
    /// Anything else; returned to the caller unchanged.
    Failed(E),
}

/// Why [`ModelRegistry::run_unit`] returned no result.
#[derive(Debug, thiserror::Error)]
pub enum RunError<E: fmt::Display> {
    /// Memory or registry state.
    #[error(transparent)]
    Registry(#[from] RegistryError),
    /// The executor's own error.
    #[error("{0}")]
    Failed(E),
}

struct Entry {
    loader: Arc<dyn ModelLoader>,
    residency: Residency,
    class: Class,
    order: Option<usize>,
    state: ModelState,
    weights: Option<Lease>,
    model: Option<Arc<dyn LoadedModel>>,
    workspace: Option<Lease>,
    work: usize,
    last_used: Instant,
    load_time: Option<Duration>,
    failure: Option<LoadFailure>,
}

type Entries = BTreeMap<ModelId, Entry>;

struct Shared {
    gov: Arc<EvictingGovernor>,
    clock: Arc<dyn Clock>,
    settings: RegistrySettings,
    entries: Mutex<Entries>,
    /// The idle reaper while anything holds it ([`ModelRegistry::idle_reaper`]).
    reaper: Mutex<Weak<IdleReaper>>,
}

impl Shared {
    /// A panic elsewhere cannot leave an entry half-updated in a way that breaks the bounds
    /// (every field is set together under the lock), so a poisoned lock is used.
    fn lock(&self) -> MutexGuard<'_, Entries> {
        self.entries.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Counts one queued or running item of a model; the registry never evicts a model while one
/// is alive. Dropping it marks the model used now.
#[must_use = "dropping the guard ends the work at once"]
pub struct WorkGuard {
    shared: Arc<Shared>,
    id: ModelId,
}

impl fmt::Debug for WorkGuard {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("WorkGuard").field("id", &self.id).finish()
    }
}

impl Drop for WorkGuard {
    fn drop(&mut self) {
        let now = self.shared.clock.now();
        if let Some(e) = self.shared.lock().get_mut(&self.id) {
            e.work = e.work.saturating_sub(1);
            e.last_used = now;
        }
    }
}

/// A ready model with one unit of work counted against it.
pub struct ModelHandle {
    model: Arc<dyn LoadedModel>,
    work: WorkGuard,
}

impl fmt::Debug for ModelHandle {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ModelHandle")
            .field("id", &self.work.id)
            .finish_non_exhaustive()
    }
}

impl ModelHandle {
    /// The model's id.
    pub fn id(&self) -> &ModelId {
        &self.work.id
    }

    /// The loaded model.
    pub fn model(&self) -> &dyn LoadedModel {
        &*self.model
    }
}

/// The model registry (module docs). Cheap to clone; clones share the state.
#[derive(Clone)]
pub struct ModelRegistry(Arc<Shared>);

impl fmt::Debug for ModelRegistry {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ModelRegistry")
            .field("settings", &self.0.settings)
            .finish_non_exhaustive()
    }
}

impl ModelRegistry {
    /// An empty registry leasing from `gov`.
    pub fn new(
        gov: Arc<EvictingGovernor>,
        clock: Arc<dyn Clock>,
        settings: RegistrySettings,
    ) -> Self {
        Self(Arc::new(Shared {
            gov,
            clock,
            settings,
            entries: Mutex::default(),
            reaper: Mutex::new(Weak::new()),
        }))
    }

    /// The live gate of this registry's card: each model's runner is spawned with it.
    pub fn live_gate(&self) -> Arc<crate::runner::Gate> {
        self.0.gov.live_gate()
    }

    /// Register a model serving the `bulk` class; it starts [`ModelState::Absent`].
    ///
    /// # Errors
    ///
    /// [`RegistryError::Duplicate`] when the id is already registered.
    pub fn register(&self, spec: ModelSpec) -> Result<(), RegistryError> {
        self.register_as(spec, Class::Bulk)
    }

    /// Register a model serving `class`, which orders its eviction against the other lazy
    /// models (module docs); it starts [`ModelState::Absent`].
    ///
    /// # Errors
    ///
    /// [`RegistryError::Duplicate`] when the id is already registered.
    pub fn register_as(&self, spec: ModelSpec, class: Class) -> Result<(), RegistryError> {
        let order = self
            .0
            .settings
            .load_order
            .iter()
            .position(|m| *m == spec.id);
        let now = self.0.clock.now();
        let mut entries = self.0.lock();
        if entries.contains_key(&spec.id) {
            return Err(RegistryError::Duplicate(spec.id));
        }
        entries.insert(
            spec.id,
            Entry {
                loader: spec.loader,
                residency: spec.residency,
                class,
                order,
                state: ModelState::Absent,
                weights: None,
                model: None,
                workspace: None,
                work: 0,
                last_used: now,
                load_time: None,
                failure: None,
            },
        );
        Ok(())
    }

    /// Forget a model whose files are being removed: an idle lazy model on the card is unloaded
    /// first (its leases given back), a model off the card is dropped at once. A later
    /// [`Self::acquire`] of the id is [`RegistryError::Unknown`] until it is registered again.
    /// Blocking: the adapter frees its memory on the calling thread.
    ///
    /// # Errors
    ///
    /// [`RegistryError::Unknown`] for an unregistered id; [`RegistryError::InUse`] while it
    /// loads or unloads, is pinned, or has queued or running work.
    pub fn unregister(&self, id: &ModelId) -> Result<(), RegistryError> {
        let shared = &self.0;
        let mut entries = shared.lock();
        let e = entries
            .get(id)
            .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
        match e.state {
            ModelState::Absent if e.work == 0 => {}
            ModelState::Ready if e.work == 0 && e.residency == Residency::Lazy => {
                policy::unload(shared, &mut entries, id, None);
            }
            _ => return Err(RegistryError::InUse(id.clone())),
        }
        entries.remove(id);
        tracing::info!(model = %id, "model unregistered");
        Ok(())
    }

    /// Where a model is, if it is registered.
    pub fn state(&self, id: &ModelId) -> Option<ModelState> {
        self.0.lock().get(id).map(|e| e.state)
    }

    /// Count one queued item of `id`, so the model is not evicted while the item waits.
    ///
    /// # Errors
    ///
    /// [`RegistryError::Unknown`] for an unregistered id.
    pub fn work(&self, id: &ModelId) -> Result<WorkGuard, RegistryError> {
        let mut entries = self.0.lock();
        let e = entries
            .get_mut(id)
            .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
        e.work += 1;
        Ok(self.guard(id))
    }

    /// Load every pinned model, in `registry.load_order` first and then by id. Blocking.
    ///
    /// # Errors
    ///
    /// The first model that could not load.
    pub fn load_pinned(&self) -> Result<(), RegistryError> {
        let mut pinned: Vec<(usize, ModelId)> = self
            .0
            .lock()
            .iter()
            .filter(|(_, e)| e.residency == Residency::Pinned)
            .map(|(id, e)| (e.order.unwrap_or(usize::MAX), id.clone()))
            .collect();
        pinned.sort();
        for (_, id) in pinned {
            let now = self.0.clock.now();
            drop(self.acquire(&id, now)?);
        }
        Ok(())
    }

    /// The model, loading it first if it is absent (blocking). `waiting_since` is when the
    /// request started waiting for it: it bounds the wait (`admission.load_wait_s`) and lifts
    /// the minimum residency of an idle model once it exceeds twice the measured load time.
    ///
    /// A load the allocator refuses evicts idle memory and is tried once more; if that does
    /// not make room either, the answer is the same retryable wait as for a load the budget
    /// refuses. A load that does not succeed is recorded in [`Self::health`] until one does.
    ///
    /// # Errors
    ///
    /// [`RegistryError::Wait`] while room cannot be made yet, then
    /// [`RegistryError::ResourceExhausted`]; [`RegistryError::LoadOrder`];
    /// [`RegistryError::Load`] when the adapter fails for another reason than memory.
    pub fn acquire(
        &self,
        id: &ModelId,
        waiting_since: Instant,
    ) -> Result<ModelHandle, RegistryError> {
        let mut evicted = false;
        loop {
            match self.attempt(id, waiting_since) {
                Ok(Attempt::Ready(handle)) => return Ok(handle),
                Ok(Attempt::OutOfMemory) => {
                    let shared = &self.0;
                    let now = shared.clock.now();
                    let mut entries = shared.lock();
                    if !evicted
                        && policy::evict_after_oom(shared, &mut entries, id, waiting_since, now)
                    {
                        evicted = true;
                        continue;
                    }
                    let err = policy::wait(shared, &entries, id, waiting_since, now);
                    policy::record_failure(
                        shared,
                        &mut entries,
                        id,
                        FailureReason::OutOfMemory,
                        &err,
                    );
                    return Err(err);
                }
                Err(err) => {
                    let reason = match &err {
                        RegistryError::ResourceExhausted { .. } => {
                            let waited =
                                self.0.clock.now().saturating_duration_since(waiting_since);
                            self.0.gov.events().waited(id, waited);
                            FailureReason::InsufficientMemory
                        }
                        RegistryError::Load { .. } => FailureReason::LoadFailed,
                        _ => return Err(err),
                    };
                    policy::record_failure(&self.0, &mut self.0.lock(), id, reason, &err);
                    return Err(err);
                }
            }
        }
    }

    /// One try at [`Self::acquire`]: the model if it is ready or loads now, or
    /// [`Attempt::OutOfMemory`] when the adapter's allocator refused the load (nothing of it
    /// stays allocated, the weights lease is given back).
    fn attempt(&self, id: &ModelId, waiting_since: Instant) -> Result<Attempt, RegistryError> {
        let shared = &self.0;
        let now = shared.clock.now();
        let mut entries = shared.lock();
        let e = entries
            .get_mut(id)
            .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
        match (e.state, e.model.clone()) {
            (ModelState::Ready, Some(model)) => {
                e.work += 1;
                return Ok(Attempt::Ready(self.handle(id, model)));
            }
            (ModelState::Absent, _) => {}
            _ => return Err(policy::wait(shared, &entries, id, waiting_since, now)),
        }
        let resident_before = resident(&entries);
        policy::check_order(shared, &mut entries, id, waiting_since, now)?;
        let Some(lease) = policy::weights_with_room(shared, &mut entries, id, waiting_since, now)
        else {
            return Err(policy::wait(shared, &entries, id, waiting_since, now));
        };
        let evicted: Vec<ModelId> = resident_before
            .into_iter()
            .filter(|k| entries.get(k).is_none_or(|e| e.state == ModelState::Absent))
            .collect();
        let loader = match entries.get_mut(id) {
            Some(e) => {
                e.state = ModelState::Loading;
                e.work += 1;
                Arc::clone(&e.loader)
            }
            None => return Err(RegistryError::Unknown(id.clone())),
        };
        drop(entries);
        let started = shared.clock.now();
        shared
            .gov
            .events()
            .waited(id, started.saturating_duration_since(waiting_since));
        let loaded = loader.load(&lease);
        let done = shared.clock.now();
        let mut entries = shared.lock();
        let e = entries
            .get_mut(id)
            .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
        match loaded {
            Ok(model) => {
                let took = done.saturating_duration_since(started);
                tracing::info!(
                    model = %id,
                    lease_mib = lease.bytes().div_ceil(MIB),
                    batch = loader.fit(lease.bytes()).and_then(|f| f.batch),
                    took_ms = took.as_millis(),
                    evicted = ?evicted.iter().map(ModelId::as_str).collect::<Vec<_>>(),
                    "model loaded"
                );
                e.state = ModelState::Ready;
                e.weights = Some(lease);
                e.model = Some(Arc::clone(&model));
                e.load_time = Some(took);
                e.last_used = done;
                e.failure = None;
                drop(entries);
                shared.gov.events().load_took(id, took);
                shared.gov.events().model_loaded(id, true);
                Ok(Attempt::Ready(self.handle(id, model)))
            }
            Err(error) => {
                e.state = ModelState::Absent;
                e.work = e.work.saturating_sub(1);
                match error {
                    LoadError::OutOfMemory => Ok(Attempt::OutOfMemory),
                    LoadError::Failed(_) => Err(RegistryError::Load {
                        model: id.clone(),
                        error,
                    }),
                }
            }
        }
    }

    /// [`Self::acquire`], asked again after each [`RegistryError::Wait`] once its hint has passed
    /// (at most `poll_cap`, so a long hint is rechecked sooner), until the model is ready or any
    /// other answer comes: [`RegistryError::ResourceExhausted`] once the request has waited
    /// `admission.load_wait_s`, which bounds the loop. Blocking, like every load: call it on a
    /// model runner thread or the blocking pool. `waiting_since` is on the registry's clock
    /// ([`Self::now`]).
    ///
    /// # Errors
    ///
    /// Every error of [`Self::acquire`] except `Wait`.
    pub fn acquire_waiting(
        &self,
        id: &ModelId,
        waiting_since: Instant,
        poll_cap: Duration,
    ) -> Result<ModelHandle, RegistryError> {
        loop {
            match self.acquire(id, waiting_since) {
                Err(RegistryError::Wait { retry_after, .. }) => {
                    std::thread::sleep(retry_after.min(poll_cap));
                }
                answer => return answer,
            }
        }
    }

    /// Whether `id` could be loaded under this budget at all, from the books alone and without
    /// waiting: a model that is on the card or loading is admitted, and so is one that fits now,
    /// fits after eviction or waits only for another process's memory. A model that cannot be
    /// held even with every evictable lease given back is refused with the figures, logged once
    /// per call, so work that needs it is turned away before any of it is done.
    ///
    /// # Errors
    ///
    /// [`RegistryError::Unknown`] for an unregistered id; [`RegistryError::NoRoom`] when the
    /// model can never fit.
    pub fn admit(&self, id: &ModelId) -> Result<(), RegistryError> {
        let entries = self.0.lock();
        let e = entries
            .get(id)
            .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
        if e.state != ModelState::Absent {
            return Ok(());
        }
        let room = self.0.gov.room(policy::least_need(e));
        if !room.never_fits() {
            return Ok(());
        }
        tracing::warn!(
            model = %id,
            need_bytes = room.need_bytes,
            budget_bytes = room.budget_bytes,
            leased_bytes = room.leased_bytes,
            evictable_bytes = room.evictable_bytes,
            "a model cannot be held under the VRAM budget, not even at its smallest batch: raise gpu.vram_budget_mb or unpin models"
        );
        Err(RegistryError::NoRoom {
            model: id.clone(),
            room,
        })
    }

    /// Every registered model's health, by id.
    pub fn health(&self) -> Vec<(ModelId, ModelHealth)> {
        self.0
            .lock()
            .iter()
            .map(|(id, e)| {
                (
                    id.clone(),
                    ModelHealth {
                        state: e.state,
                        class: e.class,
                        failure: e.failure.clone(),
                    },
                )
            })
            .collect()
    }

    /// Now, on the registry's clock: the time a caller measures a `waiting_since` from.
    pub fn now(&self) -> Instant {
        self.0.clock.now()
    }

    /// Unload every lazy model with no queued or running work that has not been used for
    /// `idle` (and is past `registry.min_residency_s`); returns the ids unloaded, in eviction
    /// order. Blocking: the adapters free their memory on the calling thread.
    pub fn evict_idle(&self, idle: Duration) -> Vec<ModelId> {
        let shared = &self.0;
        let now = shared.clock.now();
        let limit = idle.max(shared.settings.min_residency);
        let mut entries = shared.lock();
        let ids = policy::idle_lazy_in_order(&entries, None)
            .into_iter()
            .filter(|id| {
                entries
                    .get(id)
                    .is_some_and(|e| now.saturating_duration_since(e.last_used) >= limit)
            })
            .collect::<Vec<_>>();
        for id in &ids {
            policy::unload(shared, &mut entries, id, Some(EvictReason::Idle));
        }
        ids
    }

    /// Gives memory the process holds but no allocation uses back to the device
    /// ([`EvictingGovernor::release_unused`]); returns the bytes given back. Every unload does
    /// this; the idle reaper also calls it on each tick, for blocks whose frees the device had
    /// not reached when their model's unload trimmed.
    pub fn release_unused(&self) -> u64 {
        self.0.gov.release_unused()
    }

    /// The registry's idle reaper ([`IdleReaper`]), started by the first caller and shared by
    /// every later one while any of them holds it. The registry has one idle limit: a reaper that
    /// runs keeps the limit it was started with, and a caller asking for another is told so in
    /// the log.
    ///
    /// # Errors
    ///
    /// The reaper's thread cannot start.
    pub fn idle_reaper(&self, idle: Duration) -> std::io::Result<Arc<IdleReaper>> {
        let mut slot = self.0.reaper.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(running) = slot.upgrade() {
            if running.idle() != idle {
                tracing::warn!(
                    running_s = running.idle().as_secs(),
                    asked_s = idle.as_secs(),
                    "the idle reaper already runs with another idle limit; it keeps its own"
                );
            }
            return Ok(running);
        }
        let reaper = Arc::new(IdleReaper::spawn(self.clone(), idle)?);
        *slot = Arc::downgrade(&reaper);
        Ok(reaper)
    }

    /// Run one unit of `class` items on a ready model with a workspace leased for it, applying
    /// rule 5: on the first OOM the batch-class cap shrinks, idle memory is evicted and the unit
    /// runs once more; a second OOM fails this unit only. Blocking.
    ///
    /// # Errors
    ///
    /// [`RegistryError::Shrink`] when no workspace fits; [`RegistryError::UnitOutOfMemory`]
    /// after the second OOM; the executor's own error.
    pub fn run_unit<R, E: fmt::Display>(
        &self,
        handle: &ModelHandle,
        class: u32,
        mut unit: impl FnMut(&dyn LoadedModel, &Lease) -> Result<R, UnitError<E>>,
    ) -> Result<R, RunError<E>> {
        let id = handle.id();
        let mut retried = false;
        loop {
            let workspace = policy::take_workspace(&self.0, id, class)?;
            match unit(handle.model(), &workspace) {
                Ok(r) => {
                    self.cache_workspace(id, workspace);
                    return Ok(r);
                }
                Err(UnitError::Failed(e)) => {
                    self.cache_workspace(id, workspace);
                    return Err(RunError::Failed(e));
                }
                Err(UnitError::OutOfMemory) => {
                    drop(workspace);
                    let class_cap = self.0.gov.class_cap(id).shrink_below(class);
                    tracing::warn!(model = %id, class, class_cap, retried, "a unit ran out of device memory");
                    if retried {
                        return Err(RegistryError::UnitOutOfMemory {
                            model: id.clone(),
                            class,
                        }
                        .into());
                    }
                    retried = true;
                    policy::evict(
                        &self.0,
                        &mut self.0.lock(),
                        (u64::MAX, EvictReason::Workspace),
                        Some(id),
                        false,
                    );
                }
            }
        }
    }

    fn cache_workspace(&self, id: &ModelId, workspace: Lease) {
        if let Some(e) = self.0.lock().get_mut(id) {
            e.workspace = Some(workspace);
        }
    }

    fn guard(&self, id: &ModelId) -> WorkGuard {
        WorkGuard {
            shared: Arc::clone(&self.0),
            id: id.clone(),
        }
    }

    fn handle(&self, id: &ModelId, model: Arc<dyn LoadedModel>) -> ModelHandle {
        ModelHandle {
            model,
            work: self.guard(id),
        }
    }
}

/// One try of [`ModelRegistry::acquire`].
enum Attempt {
    /// The model, with one unit of work counted.
    Ready(ModelHandle),
    /// The adapter's allocator refused the load.
    OutOfMemory,
}

/// The models on the card or on their way to it.
fn resident(entries: &Entries) -> Vec<ModelId> {
    entries
        .iter()
        .filter(|(_, e)| e.state != ModelState::Absent)
        .map(|(k, _)| k.clone())
        .collect()
}

/// Whether evicting can make room for `bytes` at all, from the governor's books; when it
/// cannot, nothing is evicted for nothing.
fn can_evict_for(gov: &EvictingGovernor, bytes: u64) -> bool {
    gov.pressure(bytes) != Pressure::Shrink
}

/// The weights lease of `e` in the room available now: the size its loader fits there
/// ([`ModelLoader::fit`]), beside what its load leases itself. A model loaded at a chosen batch
/// says so in the log, with the figures the batch was chosen by.
fn lease_fitting(gov: &EvictingGovernor, id: &ModelId, e: &Entry) -> Option<Lease> {
    let free = gov.available_bytes();
    let fit = e.loader.fit(free.checked_sub(e.loader.load_bytes())?)?;
    let lease = gov.lease_weights(id, fit.bytes, e.residency).ok()?;
    if let Some(batch) = fit.batch {
        let mib = |b: u64| b.div_ceil(MIB);
        tracing::info!(
            model = %id,
            batch,
            lease_mib = mib(fit.bytes),
            largest_mib = mib(e.loader.weights_bytes()),
            budget_mib = mib(gov.room(0).effective_bytes),
            free_mib = mib(free),
            "a model is loaded at the largest batch its lease fits"
        );
    }
    Some(lease)
}
