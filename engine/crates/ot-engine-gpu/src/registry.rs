//! The model registry: which models are on the card, and the load / evict policy.
//!
//! - **One weight copy per model.** A model is [`ModelState::Absent`], `Loading`, `Ready` or
//!   `Evicting`; concurrency comes from batching, never from a second copy.
//! - **Everything that allocates holds a lease** from the [`EvictingGovernor`]: the weights
//!   while the model is resident, a workspace while a unit runs (cached on the model between
//!   units, so the next unit reuses it).
//! - **Sticky weights, elastic workspaces.** To make room the registry gives back idle cached
//!   workspaces first (least recently used), then the weights of a `Lazy` model with no queued
//!   or running work that gives way to the waiter: idle for twice its own measured load time (at
//!   most `registry.min_residency_s`), of a lower class than the waiter, or any once the waiter
//!   has waited twice its own load time (policy module docs). Never a model with work in flight,
//!   never a `Pinned` model. An adapter frees its memory outside the registry's lock.
//! - **Eviction order by class**: each model has the admission
//!   class it serves ([`ModelRegistry::register_as`]); weights of a lower class go first
//!   (backfill, then bulk, interactive, live), the least recently used first within a class.
//!   A model registered without one is `bulk`.
//! - **Idle eviction** ([`ModelRegistry::evict_idle`]): a lazy model unused for longer than the
//!   caller's idle limit gives its memory back without waiting for another load to need it.
//! - **One model of an exclusive group** ([`ModelRegistry::register_exclusive`], `exclusive`):
//!   the member a request asks for stays and its idle siblings are given back first, so choosing
//!   another Whisper model swaps the one on the card while the engine runs. Only the kept member
//!   of a [`Keep::Chosen`] group (the deployment's chosen Whisper model) stays when idle.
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
//! - **A load waits instead of thrashing, but not for long.** An idle model inside its hold is
//!   evicted for a waiter of the same or a lower class only once the waiter has waited twice its
//!   own load time (measured, or estimated from its bytes at the card's last load rate), or
//!   `admission.load_wait_s`: a load is never refused for memory an idle model holds, and no
//!   idle model is unloaded for a load that would still not fit after it (`policy`). A model
//!   that could only be leased a smaller batch while an idle model is inside its hold waits for
//!   that hold instead (its lease is fixed for its residency). Past the wait, with nothing idle to
//!   evict, the answer is `RESOURCE_EXHAUSTED` with a retry hint. A wait is logged once per load
//!   and summarised when it ends.
//! - **A model leased small grows back.** A lazy model leased below its largest size is, when a
//!   request finds it idle and the room for a larger lease is free, unloaded and loaded again at
//!   the larger size, at most once per `registry.min_residency_s` (`regrow`).
//! - **OOM is handled once** ([`ModelRegistry::run_unit`]): the model's batch-class cap shrinks,
//!   idle memory is evicted (whatever its minimum residency: the unit is running now) and the
//!   unit is retried once; a second OOM fails that unit alone, as a retryable busy answer. A
//!   workspace that does not fit evicts idle memory the same way before it is refused.
//! - **Live sessions come first** (`registry/live_yield.rs`): a live session beyond the live reserve on a
//!   full card unloads idle memory whatever its hold, halves the batch caps of models at work,
//!   and takes the workspace of the next unit that ends instead of letting it be cached. A unit
//!   that runs is never stopped.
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
//! (`triton-inference-server/server/docs/user_guide/model_management.md`); its explicit mode does not evict, so the eviction
//! policy here is the engine's own.

mod error;
mod exclusive;
mod health;
mod live_yield;
mod policy;
mod reaper;
mod regrow;
mod room;
mod wait_log;

use std::any::Any;
use std::collections::BTreeMap;
use std::fmt;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, Weak};
use std::time::{Duration, Instant};

use ot_engine_config::{EngineConfig, Residency as CfgResidency};
use ot_engine_core::Class;

use crate::clock::Clock;
use crate::governor::{
    EvictReason, EvictingGovernor, Governor, Lease, MIB, ModelId, Pressure, Residency,
};

pub use error::{RegistryError, RunError, UnitError};
pub use exclusive::{Group, Keep};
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
    /// `registry.min_residency_s`: the longest an idle lazy model holds its memory against a
    /// waiting load (it holds twice its measured load time, at most this), and the least time
    /// the idle reaper leaves it on the card after its last use.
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
    /// The wait for device memory in progress, logged once ([`wait_log`]).
    waiting: Option<wait_log::Waiting>,
    /// When the model was last reloaded to grow its lease ([`regrow`]).
    regrown_at: Option<Instant>,
    /// Items in the model's last unit: what a live session halves its batch cap below
    /// (`registry/live_yield.rs`). 0 before its first unit.
    unit_class: u32,
    /// The exclusive group the model belongs to, if any (`exclusive`).
    group: Option<Group>,
    /// The deployment's chosen member of its group ([`ModelRegistry::keep`]).
    chosen: bool,
}

type Entries = BTreeMap<ModelId, Entry>;

struct Shared {
    gov: Arc<EvictingGovernor>,
    clock: Arc<dyn Clock>,
    settings: RegistrySettings,
    entries: Mutex<Entries>,
    /// The idle reaper while anything holds it ([`ModelRegistry::idle_reaper`]).
    reaper: Mutex<Weak<IdleReaper>>,
    /// Bytes a second of the card's last measured load, which estimates the load time of a
    /// model that has not loaded yet.
    load_rate: AtomicU64,
}

impl Shared {
    /// A panic elsewhere cannot leave an entry half-updated in a way that breaks the bounds
    /// (every field is set together under the lock), so a poisoned lock is used.
    fn lock(&self) -> MutexGuard<'_, Entries> {
        self.entries.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn load_rate(&self) -> u64 {
        self.load_rate.load(Ordering::Relaxed)
    }

    /// Records a load of `bytes` that took `took`; a load too short to time says nothing.
    fn measured_load(&self, bytes: u64, took: Duration) {
        let ms = u64::try_from(took.as_millis()).unwrap_or(u64::MAX);
        if let Some(rate) = bytes.saturating_mul(1000).checked_div(ms) {
            self.load_rate.store(rate, Ordering::Relaxed);
        }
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
            load_rate: AtomicU64::new(policy::SEED_LOAD_RATE),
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
        self.register_entry(spec, class, None)
    }

    /// [`Self::register_as`] in the exclusive group `group`: models that do the same job, of
    /// which the card holds one. A request for one gives its idle siblings back first, past their
    /// hold and never with work in flight, even when the card has room for both; what the idle
    /// reaper keeps is the group's [`Keep`].
    ///
    /// # Errors
    ///
    /// [`RegistryError::Duplicate`] when the id is already registered.
    pub fn register_exclusive(
        &self,
        spec: ModelSpec,
        class: Class,
        group: Group,
    ) -> Result<(), RegistryError> {
        self.register_entry(spec, class, Some(group))
    }

    fn register_entry(
        &self,
        spec: ModelSpec,
        class: Class,
        group: Option<Group>,
    ) -> Result<(), RegistryError> {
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
                waiting: None,
                regrown_at: None,
                unit_class: 0,
                group,
                chosen: false,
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
        let unloading = match e.state {
            ModelState::Absent if e.work == 0 => None,
            ModelState::Ready if e.work == 0 && e.residency == Residency::Lazy => {
                policy::take_for_unload(&mut entries, id, None)
            }
            _ => return Err(RegistryError::InUse(id.clone())),
        };
        entries.remove(id);
        drop(entries);
        drop(policy::finish_unloads(
            shared,
            unloading.into_iter().collect(),
        ));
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
    /// [`RegistryError::ResourceExhausted`]; [`RegistryError::NoRoom`] at once for a model that
    /// can never be held under the budget (as [`Self::admit`]); [`RegistryError::LoadOrder`];
    /// [`RegistryError::Load`] when the adapter fails for another reason than memory.
    pub fn acquire(
        &self,
        id: &ModelId,
        waiting_since: Instant,
    ) -> Result<ModelHandle, RegistryError> {
        let answer = self.acquire_once(id, waiting_since);
        wait_log::note(&self.0, id, &answer);
        answer
    }

    /// [`Self::acquire`] without the wait log. Each unload it runs takes a model off the card,
    /// so the loop ends.
    fn acquire_once(
        &self,
        id: &ModelId,
        waiting_since: Instant,
    ) -> Result<ModelHandle, RegistryError> {
        let mut evicted = false;
        // The models this request has unloaded so far, named in its load's log line.
        let mut gone: Vec<ModelId> = Vec::new();
        loop {
            match self.attempt(id, waiting_since, &gone) {
                Ok(Attempt::Ready(handle)) => return Ok(handle),
                Ok(Attempt::Unload(unloading)) => {
                    gone.extend(policy::finish_unloads(&self.0, unloading));
                }
                Ok(Attempt::OutOfMemory) => {
                    let shared = &self.0;
                    let now = shared.clock.now();
                    let mut entries = shared.lock();
                    if !evicted {
                        evicted = true;
                        let unloading =
                            policy::evict_after_oom(shared, &mut entries, id, waiting_since, now);
                        if !unloading.is_empty() {
                            drop(entries);
                            gone.extend(policy::finish_unloads(shared, unloading));
                            continue;
                        }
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
                        RegistryError::NoRoom { .. } => FailureReason::InsufficientMemory,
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
    fn attempt(
        &self,
        id: &ModelId,
        waiting_since: Instant,
        evicted: &[ModelId],
    ) -> Result<Attempt, RegistryError> {
        let shared = &self.0;
        let now = shared.clock.now();
        let mut entries = shared.lock();
        let siblings = exclusive::siblings_to_release(shared, &mut entries, id, now);
        if !siblings.is_empty() {
            return Ok(Attempt::Unload(siblings));
        }
        let e = entries
            .get_mut(id)
            .ok_or_else(|| RegistryError::Unknown(id.clone()))?;
        match (e.state, e.model.clone()) {
            (ModelState::Ready, Some(model)) => {
                if let Some(itself) = regrow::due(shared, &mut entries, id, now) {
                    return Ok(Attempt::Unload(vec![itself]));
                }
                let Some(e) = entries.get_mut(id) else {
                    return Err(RegistryError::Unknown(id.clone()));
                };
                e.work += 1;
                return Ok(Attempt::Ready(self.handle(id, model)));
            }
            (ModelState::Absent, _) => {}
            _ => return Err(policy::wait(shared, &entries, id, waiting_since, now)),
        }
        if let Some(refused) = entries
            .get(id)
            .and_then(|e| policy::never_fits(shared, id, e))
        {
            return Err(refused);
        }
        let later = policy::check_order(shared, &mut entries, id, waiting_since, now)?;
        if !later.is_empty() {
            return Ok(Attempt::Unload(later));
        }
        let lease = match policy::weights_with_room(shared, &mut entries, id, waiting_since, now) {
            policy::Room::Lease(lease) => lease,
            policy::Room::Unload(unloading) => return Ok(Attempt::Unload(unloading)),
            policy::Room::Wait => {
                return Err(policy::wait(shared, &entries, id, waiting_since, now));
            }
        };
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
                shared.measured_load(lease.bytes(), took);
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
        policy::never_fits(&self.0, id, e).map_or(Ok(()), Err)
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
    /// `idle` (and is past `registry.min_residency_s`), but the kept member of a [`Keep::Chosen`]
    /// group (the deployment's chosen Whisper model); returns the ids unloaded, in eviction order. Blocking: the adapters free
    /// their memory on the calling thread.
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
                    && !exclusive::is_kept(&entries, id)
            })
            .collect::<Vec<_>>();
        let unloading = ids
            .iter()
            .filter_map(|id| policy::take_for_unload(&mut entries, id, Some(EvictReason::Idle)))
            .collect();
        drop(entries);
        drop(policy::finish_unloads(shared, unloading));
        ids
    }

    /// Gives memory the process holds but no allocation uses back to the device
    /// ([`EvictingGovernor::release_unused`]); returns the bytes given back. Every unload does
    /// this; the idle reaper also calls it on each tick, for blocks whose frees the device had
    /// not reached when their model's unload trimmed.
    pub(crate) fn release_unused(&self) -> u64 {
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
            let workspace = self.workspace(id, class)?;
            match unit(handle.model(), &workspace) {
                Ok(r) => {
                    self.cache_workspace(id, workspace);
                    self.0.gov.class_cap(id).note_success(class);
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
                    let unloading = policy::evict(
                        &self.0,
                        &mut self.0.lock(),
                        (u64::MAX, EvictReason::Workspace),
                        Some(id),
                        true,
                    );
                    drop(policy::finish_unloads(&self.0, unloading));
                }
            }
        }
    }

    /// A workspace for a `class`-item unit of `id`: the cached one, a new lease, or one leased
    /// after idle models gave their room back whatever their hold (the unit is running now). A
    /// refusal lowers the model's batch-class cap and is a retryable busy answer.
    fn workspace(&self, id: &ModelId, class: u32) -> Result<Lease, RegistryError> {
        let shared = &self.0;
        // A statement of its own, so the lock is released before any unload.
        let answer = policy::workspace_or_room(shared, &mut shared.lock(), id, class)?;
        let need = match answer {
            Ok(lease) => return Ok(lease),
            Err((need, unloading)) => {
                let any = !unloading.is_empty();
                drop(policy::finish_unloads(shared, unloading));
                any.then_some(need)
            }
        };
        if let Some(need) = need
            && let Ok(lease) = shared.gov.lease_workspace(id, need)
        {
            return Ok(lease);
        }
        let class_cap = shared.gov.class_cap(id).shrink_below(class);
        Err(RegistryError::Shrink {
            model: id.clone(),
            class,
            class_cap,
        })
    }

    /// Keeps a finished unit's workspace on the model for its next unit, unless a live session
    /// is waiting for room: then it is given back at once (`registry/live_yield.rs`).
    fn cache_workspace(&self, id: &ModelId, workspace: Lease) {
        if self.0.gov.live_claimed() > 0 {
            drop(workspace);
            return;
        }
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
    /// Models to unload, outside the lock, before the next try.
    Unload(Vec<policy::Unloading>),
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
