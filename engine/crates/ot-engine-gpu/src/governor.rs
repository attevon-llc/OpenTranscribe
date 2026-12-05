//! The VRAM ledger: one accounting of what the engine holds on the card.
//!
//! [`Governor`] is the interface of docs/design/v080_opt_wave1_plan.md section 2.3.
//! [`StaticLedger`] is the Wave 1 implementation: leases are summed against a budget from the
//! profile and checked against what the device reports free. It never evicts; L2-C replaces it
//! with the evicting governor behind the same trait. Resources and leases follow Triton's rate
//! limiter model (`docs/user_guide/rate_limiter.md`): a request names what it needs, is granted
//! a lease or refused, and gives the lease back when done.

use std::collections::BTreeMap;
use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use crate::GpuError;

const MIB: u64 = 1024 * 1024;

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
    /// Loaded on first use; evictable once L2-C lands.
    Lazy,
}

/// What a lease holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum LeaseKind {
    /// Model weights.
    Weights,
    /// Activations, caches and scratch a model needs while it runs.
    Workspace,
}

impl fmt::Display for LeaseKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Weights => "weights",
            Self::Workspace => "workspace",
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

/// Reads what the device itself reports, so the ledger notices memory it does not account for.
pub trait VramProbe: Send + Sync {
    /// Free and total device memory in bytes.
    ///
    /// # Errors
    ///
    /// The driver or NVML call failed.
    fn mem_info(&self) -> Result<(u64, u64), GpuError>;
}

/// Why a lease was refused.
#[derive(Debug, thiserror::Error)]
#[non_exhaustive]
pub enum VramError {
    /// The leases would exceed the budget of the profile.
    #[error(
        "{model} {kind}: {requested} bytes requested, {leased} leased of a {usable}-byte budget"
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
        /// The usable budget.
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
    /// Weights or workspace.
    pub kind: LeaseKind,
    /// Residency, for weights.
    pub residency: Option<Residency>,
    /// Bytes held.
    pub bytes: u64,
}

/// What the governor accounts for, and what the device says.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VramSnapshot {
    /// Bytes leases may sum to.
    pub usable_bytes: u64,
    /// Bytes leased for weights.
    pub leased_weights_bytes: u64,
    /// Bytes leased for workspaces.
    pub leased_workspace_bytes: u64,
    /// Every live lease, in grant order.
    pub leases: Vec<LeaseInfo>,
    /// Free and total device bytes, if the probe answered.
    pub device: Option<(u64, u64)>,
}

impl VramSnapshot {
    /// Weights plus workspaces.
    pub fn leased_bytes(&self) -> u64 {
        self.leased_weights_bytes
            .saturating_add(self.leased_workspace_bytes)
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

/// Leases device memory to models (section 2.3 of the Wave 1 plan).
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

    /// Budget, leases by kind, and what the device reports.
    fn snapshot(&self) -> VramSnapshot;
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
        lock(&self.ledger).leases.remove(&self.id);
    }
}

#[derive(Debug, Default)]
struct Ledger {
    next_id: u64,
    leases: BTreeMap<u64, LeaseInfo>,
}

impl Ledger {
    fn total(&self, kind: Option<LeaseKind>) -> u64 {
        self.leases
            .values()
            .filter(|l| kind.is_none_or(|k| l.kind == k))
            .map(|l| l.bytes)
            .fold(0, u64::saturating_add)
    }
}

/// A lock that survives a panic elsewhere: the ledger's state is a map whose every update is
/// a single insert or remove, so it is never left half-written.
fn lock(ledger: &Mutex<Ledger>) -> MutexGuard<'_, Ledger> {
    ledger.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The Wave 1 governor: sums leases against the profile's budget, never evicts.
pub struct StaticLedger {
    usable: u64,
    probe: Arc<dyn VramProbe>,
    ledger: Arc<Mutex<Ledger>>,
}

impl fmt::Debug for StaticLedger {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("StaticLedger")
            .field("usable", &self.usable)
            .finish_non_exhaustive()
    }
}

impl StaticLedger {
    /// A ledger over `budget`, checking each lease against what `probe` reports free.
    ///
    /// # Errors
    ///
    /// [`VramError::BudgetTooSmall`] when the deductions exceed the budget.
    pub fn new(budget: VramBudget, probe: Arc<dyn VramProbe>) -> Result<Self, VramError> {
        Ok(Self {
            usable: budget.usable_bytes()?,
            probe,
            ledger: Arc::default(),
        })
    }

    fn lease(
        &self,
        model: &ModelId,
        kind: LeaseKind,
        residency: Option<Residency>,
        bytes: u64,
    ) -> Result<Lease, VramError> {
        // The lock is held across the probe so two leases cannot both pass the free check
        // for the same bytes.
        let mut ledger = lock(&self.ledger);
        let leased = ledger.total(None);
        if leased.saturating_add(bytes) > self.usable {
            return Err(VramError::OverBudget {
                model: model.clone(),
                kind,
                requested: bytes,
                leased,
                usable: self.usable,
            });
        }
        let (free, _total) = self.probe.mem_info()?;
        if bytes > free {
            return Err(VramError::DeviceFull {
                model: model.clone(),
                kind,
                requested: bytes,
                free,
            });
        }
        let id = ledger.next_id;
        ledger.next_id = ledger.next_id.wrapping_add(1);
        ledger.leases.insert(
            id,
            LeaseInfo {
                model: model.clone(),
                kind,
                residency,
                bytes,
            },
        );
        Ok(Lease {
            ledger: Arc::clone(&self.ledger),
            id,
            bytes,
        })
    }
}

impl Governor for StaticLedger {
    fn lease_weights(
        &self,
        model: &ModelId,
        bytes: u64,
        residency: Residency,
    ) -> Result<Lease, VramError> {
        self.lease(model, LeaseKind::Weights, Some(residency), bytes)
    }

    fn lease_workspace(&self, model: &ModelId, bytes: u64) -> Result<Lease, VramError> {
        self.lease(model, LeaseKind::Workspace, None, bytes)
    }

    fn snapshot(&self) -> VramSnapshot {
        let device = self.probe.mem_info().ok();
        let ledger = lock(&self.ledger);
        VramSnapshot {
            usable_bytes: self.usable,
            leased_weights_bytes: ledger.total(Some(LeaseKind::Weights)),
            leased_workspace_bytes: ledger.total(Some(LeaseKind::Workspace)),
            leases: ledger.leases.values().cloned().collect(),
            device,
        }
    }
}
