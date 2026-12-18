//! The VRAM governor: one accounting of what the engine holds on the card.
//!
//! [`Governor`] is the interface models lease device memory through.
//! [`EvictingGovernor`] is its implementation: leases are summed
//! against the profile's budget, which shrinks by whatever other processes hold beyond
//! `gpu.reserved_external_mb` (NVML, fed by [`crate::NvmlSampler`]), and each lease is also
//! checked against what the device reports free. A lease beyond the budget is refused, never
//! over-committed; [`Pressure`] tells the caller whether eviction can make room or the batch
//! class has to shrink. The governor never frees anything itself: eviction is
//! [`crate::ModelRegistry`]'s, because only the registry knows which models have work in flight.
//!
//! Resources and leases follow Triton's rate limiter model (`triton-inference-server/server/docs/user_guide/rate_limiter.md`):
//! a request names what it needs, is granted a lease or refused, and gives the lease back when
//! done.
//!
//! Live sessions have a share of the budget no batch lease can take: the live reserve and the
//! claims of live sessions waiting for batch work to give way (`governor/live.rs`).

mod external;
mod live;

use std::collections::BTreeMap;
use std::fmt;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use tokio::sync::Notify;

pub use external::{ExternalLease, MemoryProbe, Overrun};
pub use live::LiveClaim;

use crate::GpuError;
use crate::caps::ClassCap;
use crate::registry::FailureReason;
use crate::runner::Gate;

pub(crate) const MIB: u64 = 1024 * 1024;

/// The name of a model in the engine config (`[models.<id>]`).
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct ModelId(Arc<str>);

impl ModelId {
    /// A model id from its config key.
    pub fn new(id: &str) -> Self {
        Self(Arc::from(id))
    }

    /// The config key.
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for ModelId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// Placement of a model's weights, as `models.<id>.residency` in the engine config.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Residency {
    /// Loaded at start and never evicted.
    Pinned,
    /// Loaded on first use; evictable when idle.
    Lazy,
}

/// What a lease holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum LeaseKind {
    /// Model weights.
    Weights,
    /// Activations, caches and scratch a model needs while it runs.
    Workspace,
    /// A device-resident search index (the live voiceprint matrix): held while sessions use
    /// it and given back by its own store, never by the model registry.
    Index,
}

impl fmt::Display for LeaseKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Weights => "weights",
            Self::Workspace => "workspace",
            Self::Index => "index",
        })
    }
}

/// The `[gpu]` figures the budget is computed from, in MiB as in the config.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VramBudget {
    /// `gpu.vram_budget_mb`: what the engine may use on this card.
    pub vram_budget_mb: u64,
    /// `gpu.headroom_mb`: slack for fragmentation and spikes.
    pub headroom_mb: u64,
    /// `gpu.reserved_external_mb`: what another process holds on this card.
    pub reserved_external_mb: u64,
    /// `gpu.pcm_arena_mb`: the DevicePcm arena, 0 until it merges.
    pub pcm_arena_mb: u64,
}

impl VramBudget {
    /// Bytes leases may sum to: budget minus headroom, external reservation and PCM arena.
    ///
    /// # Errors
    ///
    /// [`VramError::BudgetTooSmall`] when the deductions exceed the budget.
    pub fn usable_bytes(&self) -> Result<u64, VramError> {
        let deducted = self
            .headroom_mb
            .saturating_add(self.reserved_external_mb)
            .saturating_add(self.pcm_arena_mb);
        self.vram_budget_mb
            .checked_sub(deducted)
            .map(|mb| mb.saturating_mul(MIB))
            .ok_or(VramError::BudgetTooSmall {
                budget_mb: self.vram_budget_mb,
                deducted_mb: deducted,
            })
    }
}

/// Reads what the device itself reports, so the governor notices memory it does not account
/// for.
pub trait VramProbe: Send + Sync {
    /// Free and total device memory in bytes.
    ///
    /// # Errors
    ///
    /// The driver or NVML call failed.
    fn mem_info(&self) -> Result<(u64, u64), GpuError>;

    /// The device's default stream-ordered memory pool, the one `cuMemAllocAsync` (cudarc's
    /// stream allocations, and so cudakit, scriptrs, speakrs and `ot-whisper`) draws from;
    /// `None` where there is none (a host probe, a card without memory pools).
    fn pool(&self) -> Option<PoolStats> {
        None
    }

    /// Gives what the process holds but no allocation uses back to the device: the default
    /// pool's free blocks and the memory cached for CUDA graphs. Returns the bytes the pool's
    /// reservation shrank by.
    ///
    /// # Errors
    ///
    /// A driver call failed.
    fn release_unused(&self) -> Result<u64, GpuError> {
        Ok(0)
    }
}

/// The default memory pool's counters (`CU_MEMPOOL_ATTR_*` of the CUDA driver API's
/// stream-ordered allocator, section "Stream Ordered Memory Allocator").
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct PoolStats {
    /// `USED_MEM_CURRENT`: bytes of the pool live allocations hold.
    pub used_bytes: u64,
    /// `USED_MEM_HIGH`: the high-water mark of `used_bytes` since the process started.
    pub used_high_bytes: u64,
    /// `RESERVED_MEM_CURRENT`: bytes the pool holds from the device, used or not.
    pub reserved_bytes: u64,
}

/// Why a lease was refused.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum VramError {
    /// The leases would exceed the budget of the profile.
    #[error(
        "{model} {kind}: {requested} bytes requested, {leased} leased and {held} held for live \
         sessions of a {usable}-byte budget"
    )]
    OverBudget {
        /// The model asking.
        model: ModelId,
        /// What it asked for.
        kind: LeaseKind,
        /// Bytes requested.
        requested: u64,
        /// Bytes already leased.
        leased: u64,
        /// Bytes no batch lease may take: the unused part of the live reserve and what live
        /// sessions waiting for room have claimed (`governor/live.rs`). 0 for a live lease.
        held: u64,
        /// The usable budget, after what other processes hold.
        usable: u64,
    },
    /// The device has less free memory than the request, whatever the budget says.
    #[error(
        "{model} {kind}: {requested} bytes requested but the device reports {free} free; \
         another process holds more than gpu.reserved_external_mb declares"
    )]
    DeviceFull {
        /// The model asking.
        model: ModelId,
        /// What it asked for.
        kind: LeaseKind,
        /// Bytes requested.
        requested: u64,
        /// Bytes the device reports free.
        free: u64,
    },
    /// The device could not be asked.
    #[error("reading device memory: {0}")]
    Probe(#[from] GpuError),
    /// Headroom, external reservation and PCM arena add up to more than the budget.
    #[error(
        "gpu.vram_budget_mb {budget_mb} is smaller than the {deducted_mb} MiB deducted from it"
    )]
    BudgetTooSmall {
        /// The configured budget.
        budget_mb: u64,
        /// Headroom plus external reservation plus PCM arena.
        deducted_mb: u64,
    },
}

/// One live lease, as listed in a snapshot.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LeaseInfo {
    /// The model holding it.
    pub model: ModelId,
    /// Weights, workspace or index.
    pub kind: LeaseKind,
    /// Residency, for weights.
    pub residency: Option<Residency>,
    /// Bytes held.
    pub bytes: u64,
}

/// What the governor accounts for, and what the device says.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VramSnapshot {
    /// Bytes leases may sum to, after what other processes hold beyond their reservation.
    pub usable_bytes: u64,
    /// Bytes leased for weights.
    pub leased_weights_bytes: u64,
    /// Bytes leased for workspaces.
    pub leased_workspace_bytes: u64,
    /// Bytes leased for device-resident indexes.
    pub leased_index_bytes: u64,
    /// The part of the live reserve no live session holds now: committed, though nothing is
    /// allocated for it (`governor/live.rs`).
    pub live_reserved_bytes: u64,
    /// Every live lease, in grant order.
    pub leases: Vec<LeaseInfo>,
    /// Free and total device bytes, if the probe answered.
    pub device: Option<(u64, u64)>,
    /// The device's default memory pool, if it has one.
    pub pool: Option<PoolStats>,
}

impl VramSnapshot {
    /// Weights, workspaces and indexes.
    pub fn leased_bytes(&self) -> u64 {
        self.leased_weights_bytes
            .saturating_add(self.leased_workspace_bytes)
            .saturating_add(self.leased_index_bytes)
    }

    /// Device bytes in use that no lease explains: other processes, the CUDA context and
    /// allocations nobody leased. `None` when the probe did not answer.
    pub fn held_by_others_bytes(&self) -> Option<u64> {
        self.device.map(|(free, total)| {
            total
                .saturating_sub(free)
                .saturating_sub(self.leased_bytes())
        })
    }
}

/// Leases device memory to models.
pub trait Governor: Send + Sync {
    /// Lease memory for a model's weights.
    ///
    /// # Errors
    ///
    /// The budget or the device cannot hold `bytes` more.
    fn lease_weights(
        &self,
        model: &ModelId,
        bytes: u64,
        residency: Residency,
    ) -> Result<Lease, VramError>;

    /// Lease memory for a model's workspace.
    ///
    /// # Errors
    ///
    /// The budget or the device cannot hold `bytes` more.
    fn lease_workspace(&self, model: &ModelId, bytes: u64) -> Result<Lease, VramError>;

    /// Lease workspace memory that no eviction can give back while its holder lives: an arena
    /// shared by several models (the text encoders' activations), held from the first load on.
    /// It counts against the budget like any lease but never as evictable ([`Pressure`]).
    ///
    /// # Errors
    ///
    /// The budget or the device cannot hold `bytes` more.
    fn lease_fixed(&self, model: &ModelId, bytes: u64) -> Result<Lease, VramError>;

    /// Lease memory for a device-resident index named `index`. Like [`Self::lease_fixed`] it
    /// never counts as evictable: the index's own store gives it back (an index with an open
    /// session is never dropped), not the model registry.
    ///
    /// # Errors
    ///
    /// The budget or the device cannot hold `bytes` more.
    fn lease_index(&self, index: &ModelId, bytes: u64) -> Result<Lease, VramError>;

    /// Lease one live session's memory. Within the live reserve it is always granted; beyond it
    /// it is checked like any lease, but no live claim fences it (`governor/live.rs`).
    ///
    /// # Errors
    ///
    /// Beyond the reserve, the budget or the device cannot hold `bytes` more.
    fn lease_live(&self, session: &ModelId, bytes: u64) -> Result<Lease, VramError>;

    /// Fence `bytes` off from every batch lease until the claim is dropped: a live session
    /// waiting for batch work to give way holds one, so memory a batch unit gives back goes to
    /// the session and not to the next batch lease.
    fn claim_live(&self, bytes: u64) -> LiveClaim;

    /// Notified whenever a lease is given back, so a waiter re-checks without polling.
    fn released(&self) -> Arc<Notify>;

    /// Budget, leases by kind, and what the device reports.
    fn snapshot(&self) -> VramSnapshot;

    /// What other processes hold on the card now (NVML used minus this process's own use),
    /// from each NVML sample. The part beyond `gpu.reserved_external_mb` comes off the budget.
    fn observe_external(&self, bytes: u64);

    /// The card's live gate: every model runner on the card reads it, so one open live session
    /// caps every batch model at once ([`crate::sched`]).
    fn live_gate(&self) -> Arc<Gate>;
}

/// What a request for device memory needs and what the governor's books have for it, in bytes:
/// what a refusal says, so an operator can see which number to change.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Room {
    /// What the request asks for.
    pub need_bytes: u64,
    /// The profile's budget for leases, before what other processes hold.
    pub budget_bytes: u64,
    /// The budget now, after what other processes hold beyond `gpu.reserved_external_mb`.
    pub effective_bytes: u64,
    /// Bytes leased now.
    pub leased_bytes: u64,
    /// The unused part of the live reserve: not leased, but no batch lease may take it.
    pub live_reserved_bytes: u64,
    /// Of the leased bytes, what eviction could give back (workspaces and lazy weights).
    pub evictable_bytes: u64,
}

impl Room {
    /// Whether it fits now, fits after eviction, or not even then.
    pub(crate) fn pressure(&self) -> Pressure {
        let shortfall = self
            .leased_bytes
            .saturating_add(self.live_reserved_bytes)
            .saturating_add(self.need_bytes)
            .saturating_sub(self.effective_bytes);
        if shortfall == 0 {
            Pressure::None
        } else if shortfall <= self.evictable_bytes {
            Pressure::Evict
        } else {
            Pressure::Shrink
        }
    }

    /// Whether the request could not be held even with every evictable lease given back and
    /// no other process on the card: only a bigger budget or fewer pinned models makes room.
    pub fn never_fits(&self) -> bool {
        self.leased_bytes
            .saturating_sub(self.evictable_bytes)
            .saturating_add(self.live_reserved_bytes)
            .saturating_add(self.need_bytes)
            > self.budget_bytes
    }
}

impl fmt::Display for Room {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let mib = |b: u64| b.div_ceil(MIB);
        write!(
            f,
            "it needs {} MiB of VRAM; the budget for leases is {} MiB ({} MiB while other \
             processes hold memory), of which {} MiB are leased, {} MiB are reserved for live \
             sessions and {} MiB of the leased could be given back once idle",
            mib(self.need_bytes),
            mib(self.budget_bytes),
            mib(self.effective_bytes),
            mib(self.leased_bytes),
            mib(self.live_reserved_bytes),
            mib(self.evictable_bytes),
        )
    }
}

/// What a refused (or about to be refused) request needs, from the governor's books alone.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pressure {
    /// The request fits.
    None,
    /// It fits once idle workspaces or lazy weights are given back: the registry evicts.
    Evict,
    /// Even evicting every workspace and every lazy model would not make room: the batcher
    /// asks for a smaller batch class.
    Shrink,
}

/// Model lifecycle events the engine's metrics record (`ot_engine_vram_overrun_total{model}`,
/// `ot_engine_model_loaded{model}`). The server binds it to the core's metrics registry.
pub trait ModelEvents: Send + Sync {
    /// A model's allocator used more than 10% over what it declared.
    fn vram_overrun(&self, model: &ModelId);
    /// A model became ready (`true`) or was unloaded (`false`).
    fn model_loaded(&self, model: &ModelId, loaded: bool);
    /// A model's load did not succeed (`ot_engine_model_load_failures_total{model,reason}`).
    fn load_failed(&self, model: &ModelId, reason: FailureReason);
    /// A model loaded in `took` (`ot_engine_model_load_seconds{model}`).
    fn load_took(&self, _model: &ModelId, _took: Duration) {}
    /// A model was unloaded to give its memory back (`ot_engine_model_evictions_total`).
    fn evicted(&self, _model: &ModelId, _reason: EvictReason) {}
    /// A request waited `waited` for room before its model's load started, or before it was
    /// refused (`ot_engine_registry_wait_seconds{model}`).
    fn waited(&self, _model: &ModelId, _waited: Duration) {}
}

/// Why the registry unloaded a model (`reason` of `ot_engine_model_evictions_total`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EvictReason {
    /// Another model's load needed the room (or `registry.load_order` asked for it).
    Room,
    /// Unused for longer than the idle limit (the idle reaper).
    Idle,
    /// A unit's workspace needed the room.
    Workspace,
}

impl EvictReason {
    /// The label value.
    #[must_use]
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::Room => "room",
            Self::Idle => "idle",
            Self::Workspace => "workspace",
        }
    }
}

/// Records nothing: the governor and registry of tests and of a server without metrics.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct NoEvents;

impl ModelEvents for NoEvents {
    fn vram_overrun(&self, _model: &ModelId) {}
    fn model_loaded(&self, _model: &ModelId, _loaded: bool) {}
    fn load_failed(&self, _model: &ModelId, _reason: FailureReason) {}
}

/// A grant of device memory; released when dropped.
#[derive(Debug)]
#[must_use = "dropping a lease releases it at once"]
pub struct Lease {
    ledger: Arc<Mutex<Ledger>>,
    id: u64,
    bytes: u64,
}

impl Lease {
    /// Bytes this lease holds.
    pub fn bytes(&self) -> u64 {
        self.bytes
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        let mut ledger = lock(&self.ledger);
        ledger.leases.remove(&self.id);
        ledger.released.notify_waiters();
    }
}

#[derive(Debug)]
struct Entry {
    info: LeaseInfo,
    /// Held for an allocator the engine does not own ([`ExternalLease`]) or an arena shared by
    /// several models ([`Governor::lease_fixed`]) or a device index ([`Governor::lease_index`])
    /// or a live session ([`Governor::lease_live`]); the registry cannot give it back, so it
    /// never counts as evictable.
    fixed: bool,
    /// A live session's lease, drawn from the live reserve first (`governor/live.rs`).
    live: bool,
}

#[derive(Debug, Default)]
struct Ledger {
    next_id: u64,
    leases: BTreeMap<u64, Entry>,
    /// Woken when a lease is given back ([`Governor::released`]).
    released: Arc<Notify>,
}

impl Ledger {
    fn total(&self, keep: impl Fn(&Entry) -> bool) -> u64 {
        self.leases
            .values()
            .filter(|e| keep(e))
            .map(|e| e.info.bytes)
            .fold(0, u64::saturating_add)
    }

    /// The part of a live reserve of `reserve` bytes no live session holds now.
    fn unused_reserve(&self, reserve: u64) -> u64 {
        reserve.saturating_sub(self.total(|e| e.live))
    }

    fn insert(&mut self, ledger: &Arc<Mutex<Ledger>>, entry: Entry) -> Lease {
        let id = self.next_id;
        self.next_id = self.next_id.wrapping_add(1);
        let bytes = entry.info.bytes;
        self.leases.insert(id, entry);
        Lease {
            ledger: Arc::clone(ledger),
            id,
            bytes,
        }
    }
}

/// A lock that survives a panic elsewhere: the ledger's state is a map whose every update is
/// a single insert or remove, so it is never left half-written.
fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

fn info(model: &ModelId, kind: LeaseKind, residency: Option<Residency>, bytes: u64) -> LeaseInfo {
    LeaseInfo {
        model: model.clone(),
        kind,
        residency,
        bytes,
    }
}

/// The evicting governor (module docs). Cheap to share behind an `Arc`.
pub struct EvictingGovernor {
    usable: u64,
    reserved_external: u64,
    external: AtomicU64,
    probe: Arc<dyn VramProbe>,
    ledger: Arc<Mutex<Ledger>>,
    caps: Mutex<BTreeMap<ModelId, ClassCap>>,
    events: Arc<dyn ModelEvents>,
    live_gate: Arc<Gate>,
    /// Bytes of the live reserve (`governor/live.rs`).
    live_reserve: AtomicU64,
    /// Bytes live sessions waiting for room have claimed ([`LiveClaim`]).
    live_claimed: Arc<AtomicU64>,
}

impl fmt::Debug for EvictingGovernor {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("EvictingGovernor")
            .field("usable", &self.usable)
            .field("external", &self.external.load(Ordering::Relaxed))
            .finish_non_exhaustive()
    }
}

impl EvictingGovernor {
    /// A governor over `budget`, checking each lease against what `probe` reports free.
    ///
    /// # Errors
    ///
    /// [`VramError::BudgetTooSmall`] when the deductions exceed the budget.
    pub fn new(budget: VramBudget, probe: Arc<dyn VramProbe>) -> Result<Self, VramError> {
        Ok(Self {
            usable: budget.usable_bytes()?,
            reserved_external: budget.reserved_external_mb.saturating_mul(MIB),
            external: AtomicU64::new(0),
            probe,
            ledger: Arc::default(),
            caps: Mutex::default(),
            events: Arc::new(NoEvents),
            live_gate: Arc::default(),
            live_reserve: AtomicU64::new(0),
            live_claimed: Arc::default(),
        })
    }

    /// The same governor, reporting overruns and loads to `events`.
    #[must_use]
    pub fn with_events(mut self, events: Arc<dyn ModelEvents>) -> Self {
        self.events = events;
        self
    }

    /// Gives memory the process holds but no allocation uses back to the device
    /// ([`VramProbe::release_unused`]); the registry calls it after every unload. A failure is
    /// logged, never returned: the unload itself succeeded.
    pub(crate) fn release_unused(&self) -> u64 {
        match self.probe.release_unused() {
            Ok(bytes) => bytes,
            Err(e) => {
                tracing::warn!(error = %e, "unused device memory could not be released");
                0
            }
        }
    }

    /// Where model events go; the registry reports loads here too.
    pub(crate) fn events(&self) -> &Arc<dyn ModelEvents> {
        &self.events
    }

    /// The budget now: the profile's usable bytes minus what other processes hold beyond
    /// `gpu.reserved_external_mb` (that reservation is already deducted, so only the excess
    /// counts; deducting both would count the Python worker twice).
    pub fn effective_budget(&self) -> u64 {
        let excess = self
            .external
            .load(Ordering::Relaxed)
            .saturating_sub(self.reserved_external);
        self.usable.saturating_sub(excess)
    }

    /// Bytes a new batch lease may still take under the budget: what is not leased, not in the
    /// unused live reserve and not claimed by a live session waiting for room.
    pub fn available_bytes(&self) -> u64 {
        let ledger = lock(&self.ledger);
        let committed = ledger
            .total(|_| true)
            .saturating_add(self.held_for_live(&ledger));
        self.effective_budget().saturating_sub(committed)
    }

    /// Whether `bytes` more fit, fit after eviction, or need a smaller batch class.
    pub fn pressure(&self, bytes: u64) -> Pressure {
        self.room(bytes).pressure()
    }

    /// The books a request for `bytes` is judged by: what it needs, the budget now and before
    /// other processes' use, and what is leased and could be given back.
    pub fn room(&self, bytes: u64) -> Room {
        let ledger = lock(&self.ledger);
        Room {
            need_bytes: bytes,
            budget_bytes: self.usable,
            effective_bytes: self.effective_budget(),
            leased_bytes: ledger.total(|_| true),
            live_reserved_bytes: ledger.unused_reserve(self.live_reserve()),
            evictable_bytes: ledger.total(|e| {
                !e.fixed
                    && (e.info.kind == LeaseKind::Workspace
                        || e.info.residency == Some(Residency::Lazy))
            }),
        }
    }

    /// The batch-class cap of `model`, shared by its batcher, the registry (OOM) and the
    /// external lease (overrun). Unbounded until something shrinks it.
    pub fn class_cap(&self, model: &ModelId) -> ClassCap {
        lock(&self.caps).entry(model.clone()).or_default().clone()
    }

    /// Lease `declared_bytes` for an allocator the engine does not own (CTranslate2, the
    /// scriptrs caches, speakrs), and watch it with `probe`.
    ///
    /// # Errors
    ///
    /// The budget or the device cannot hold `declared_bytes` more.
    pub fn register_external(
        &self,
        model: &ModelId,
        declared_bytes: u64,
        probe: Arc<dyn MemoryProbe>,
    ) -> Result<ExternalLease, VramError> {
        let lease = self.lease(
            info(model, LeaseKind::Workspace, None, declared_bytes),
            true,
        )?;
        Ok(ExternalLease::new(
            model.clone(),
            lease,
            probe,
            self.class_cap(model),
            Arc::clone(&self.events),
        ))
    }

    /// A batch lease: everything but a live session's. It may not take the unused live reserve
    /// nor what waiting live sessions have claimed.
    fn lease(&self, info: LeaseInfo, fixed: bool) -> Result<Lease, VramError> {
        // The lock is held across the probe so two leases cannot both pass the free check
        // for the same bytes.
        let mut ledger = lock(&self.ledger);
        let leased = ledger.total(|_| true);
        let held = self.held_for_live(&ledger);
        let usable = self.effective_budget();
        if leased.saturating_add(held).saturating_add(info.bytes) > usable {
            return Err(VramError::OverBudget {
                model: info.model,
                kind: info.kind,
                requested: info.bytes,
                leased,
                held,
                usable,
            });
        }
        self.device_free_for(&info)?;
        Ok(ledger.insert(
            &self.ledger,
            Entry {
                info,
                fixed,
                live: false,
            },
        ))
    }

    /// [`VramError::DeviceFull`] when the device reports less free than `info` asks for.
    fn device_free_for(&self, info: &LeaseInfo) -> Result<(), VramError> {
        let (free, _total) = self.probe.mem_info()?;
        if info.bytes > free {
            return Err(VramError::DeviceFull {
                model: info.model.clone(),
                kind: info.kind,
                requested: info.bytes,
                free,
            });
        }
        Ok(())
    }
}

impl Governor for EvictingGovernor {
    fn lease_weights(
        &self,
        model: &ModelId,
        bytes: u64,
        residency: Residency,
    ) -> Result<Lease, VramError> {
        self.lease(
            info(model, LeaseKind::Weights, Some(residency), bytes),
            false,
        )
    }

    fn lease_workspace(&self, model: &ModelId, bytes: u64) -> Result<Lease, VramError> {
        self.lease(info(model, LeaseKind::Workspace, None, bytes), false)
    }

    fn lease_fixed(&self, model: &ModelId, bytes: u64) -> Result<Lease, VramError> {
        self.lease(info(model, LeaseKind::Workspace, None, bytes), true)
    }

    fn lease_index(&self, index: &ModelId, bytes: u64) -> Result<Lease, VramError> {
        self.lease(info(index, LeaseKind::Index, None, bytes), true)
    }

    fn lease_live(&self, session: &ModelId, bytes: u64) -> Result<Lease, VramError> {
        self.lease_for_live(info(session, LeaseKind::Workspace, None, bytes))
    }

    fn claim_live(&self, bytes: u64) -> LiveClaim {
        LiveClaim::new(Arc::clone(&self.live_claimed), bytes)
    }

    fn released(&self) -> Arc<Notify> {
        Arc::clone(&lock(&self.ledger).released)
    }

    fn snapshot(&self) -> VramSnapshot {
        let device = self.probe.mem_info().ok();
        let ledger = lock(&self.ledger);
        VramSnapshot {
            usable_bytes: self.effective_budget(),
            leased_weights_bytes: ledger.total(|e| e.info.kind == LeaseKind::Weights),
            leased_workspace_bytes: ledger.total(|e| e.info.kind == LeaseKind::Workspace),
            leased_index_bytes: ledger.total(|e| e.info.kind == LeaseKind::Index),
            live_reserved_bytes: ledger.unused_reserve(self.live_reserve()),
            leases: ledger.leases.values().map(|e| e.info.clone()).collect(),
            device,
            pool: self.probe.pool(),
        }
    }

    fn live_gate(&self) -> Arc<Gate> {
        Arc::clone(&self.live_gate)
    }

    fn observe_external(&self, bytes: u64) {
        self.external.store(bytes, Ordering::Relaxed);
    }
}
