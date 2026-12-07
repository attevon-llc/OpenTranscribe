//! Admission of NVENC playback sessions (plan section 5): a session may encode on the card only
//! while fewer than `nvenc_max_sessions` are open (consumer GeForce drivers cap concurrent NVENC
//! sessions, per NVIDIA's Video Encode and Decode GPU Support Matrix) and the VRAM governor
//! says another session's memory fits without evicting anything. A refusal is not an error: the
//! session encodes on the CPU.
//!
//! The memory is leased as an external allocation of `declared_bytes` (`nvenc_session_mib`,
//! measured by the GPU wave): the encoder lives in a child process the governor cannot see into,
//! so the probe reports the declaration and never an overrun.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use ot_engine_gpu::{EvictingGovernor, ExternalLease, GpuError, MemoryProbe, ModelId, Pressure};
use ot_engine_playback::backend::{EncoderLease, EncoderLeases};

/// The governor model name every playback encoder session leases under.
pub const NVENC_MODEL: &str = "nvenc-playback";

#[derive(Debug)]
struct Declared(u64);

impl MemoryProbe for Declared {
    fn bytes(&self) -> Result<u64, GpuError> {
        Ok(self.0)
    }
}

/// Counts open sessions and leases their memory.
#[derive(Debug)]
pub struct NvencGate {
    governor: Arc<EvictingGovernor>,
    max_sessions: usize,
    declared_bytes: u64,
    open: Arc<AtomicUsize>,
}

/// What an open session holds; dropping it frees the slot and the memory.
#[derive(Debug)]
struct Held {
    open: Arc<AtomicUsize>,
    _memory: Option<ExternalLease>,
}

impl Drop for Held {
    fn drop(&mut self) {
        self.open.fetch_sub(1, Ordering::SeqCst);
    }
}

impl NvencGate {
    /// A gate over `governor`'s card allowing `max_sessions` sessions of `declared_bytes` each.
    #[must_use]
    pub fn new(governor: Arc<EvictingGovernor>, max_sessions: u32, declared_bytes: u64) -> Self {
        Self {
            governor,
            max_sessions: usize::try_from(max_sessions).unwrap_or(usize::MAX),
            declared_bytes,
            open: Arc::new(AtomicUsize::new(0)),
        }
    }

    /// Sessions open now.
    #[must_use]
    pub fn open_sessions(&self) -> usize {
        self.open.load(Ordering::SeqCst)
    }

    /// A session's lease, or `None` when the limit is reached or the memory does not fit as it is.
    #[must_use]
    pub fn try_acquire(&self) -> Option<EncoderLease> {
        self.open
            .fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| {
                (n < self.max_sessions).then_some(n + 1)
            })
            .ok()?;
        // From here on `held` owns the slot, so every refusal below frees it by dropping.
        let mut held = Held {
            open: Arc::clone(&self.open),
            _memory: None,
        };
        if self.governor.pressure(self.declared_bytes) != Pressure::None {
            return None;
        }
        held._memory = Some(
            self.governor
                .register_external(
                    &ModelId::new(NVENC_MODEL),
                    self.declared_bytes,
                    Arc::new(Declared(self.declared_bytes)),
                )
                .ok()?,
        );
        Some(Box::new(held))
    }
}

impl EncoderLeases for NvencGate {
    fn acquire(&self) -> Option<EncoderLease> {
        self.try_acquire()
    }
}
