//! Leases for allocators the engine does not own (wave-2 plan section 5.3,
//! `register_external`): CTranslate2's pool, the scriptrs caches and speakrs' activations.
//!
//! The engine cannot ask those allocators what they hold, so the adapter declares a figure,
//! that figure is leased, and after every batch-class change the adapter calls
//! [`ExternalLease::check`] with what NVML attributes to the model (the process memory delta).
//! More than 10% over the declaration counts `ot_engine_vram_overrun_total{model}` and shrinks
//! the model's batch-class cap, so the next batch is smaller. CTranslate2's own bound is set by
//! environment before its first call (`CT2_CUDA_ALLOCATOR`,
//! `CT2_CUDA_CACHING_ALLOCATOR_CONFIG`; <https://opennmt.net/CTranslate2/environment_variables.html>);
//! this check is how the engine notices when that bound does not hold.

use std::fmt;
use std::sync::Arc;

use super::{Lease, ModelEvents, ModelId};
use crate::GpuError;
use crate::caps::ClassCap;

/// How far a model may exceed its declaration before it counts as an overrun: 10%.
const OVERRUN_PERCENT: u64 = 110;

/// What an allocator the engine does not own holds now.
pub trait MemoryProbe: Send + Sync {
    /// Device bytes attributed to the model (for example NVML's per-process figure minus the
    /// figure read before the model loaded).
    ///
    /// # Errors
    ///
    /// The NVML call failed.
    fn bytes(&self) -> Result<u64, GpuError>;
}

/// A measured overrun of a declaration.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Overrun {
    /// What the probe measured.
    pub measured: u64,
    /// What was declared and leased.
    pub declared: u64,
    /// The model's batch-class cap after the shrink.
    pub class_cap: u32,
}

/// A lease of declared bytes for an external allocator; released when dropped.
#[must_use = "dropping an external lease releases it at once"]
pub struct ExternalLease {
    model: ModelId,
    lease: Lease,
    probe: Arc<dyn MemoryProbe>,
    cap: ClassCap,
    events: Arc<dyn ModelEvents>,
}

impl fmt::Debug for ExternalLease {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ExternalLease")
            .field("model", &self.model)
            .field("declared", &self.lease.bytes())
            .finish_non_exhaustive()
    }
}

impl ExternalLease {
    pub(super) fn new(
        model: ModelId,
        lease: Lease,
        probe: Arc<dyn MemoryProbe>,
        cap: ClassCap,
        events: Arc<dyn ModelEvents>,
    ) -> Self {
        Self {
            model,
            lease,
            probe,
            cap,
            events,
        }
    }

    /// Bytes declared and leased.
    pub fn declared_bytes(&self) -> u64 {
        self.lease.bytes()
    }

    /// Compare what the allocator holds with its declaration, after a batch of `batch_size`
    /// items ran at a new class. An overrun shrinks the cap below `batch_size` and is counted.
    ///
    /// # Errors
    ///
    /// The probe failed; nothing is recorded.
    pub fn check(&self, batch_size: u32) -> Result<Option<Overrun>, GpuError> {
        let measured = self.probe.bytes()?;
        let declared = self.lease.bytes();
        let limit = u128::from(declared) * u128::from(OVERRUN_PERCENT);
        if u128::from(measured) * 100 <= limit {
            return Ok(None);
        }
        self.events.vram_overrun(&self.model);
        let class_cap = self.cap.shrink_below(batch_size);
        tracing::warn!(
            model = %self.model, measured, declared, class_cap,
            "an external allocator holds more than 10% over its declaration; batch class shrunk"
        );
        Ok(Some(Overrun {
            measured,
            declared,
            class_cap,
        }))
    }
}
