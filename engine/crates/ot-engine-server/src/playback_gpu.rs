//! Admission of GPU playback sessions: a session that encodes on the card needs
//! one of `nvenc_max_sessions` NVENC slots (consumer GeForce drivers cap concurrent NVENC
//! sessions, per NVIDIA's Video Encode and Decode GPU Support Matrix) and `nvenc_session_mib` of
//! VRAM; one that only decodes (NVDEC, then libx264) needs `nvdec_session_mib`. Memory is granted
//! only when the VRAM governor says it fits without evicting anything, so live transcription
//! keeps the card. A refusal is not an error: the session moves that step to the CPU
//! (`ot_engine_playback::pipeline`).
//!
//! The memory is leased as an external allocation of the declared size (measured by the GPU
//! test run): the codecs live in a child process the governor cannot see into, so the probe reports
//! the declaration and never an overrun.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use ot_engine_gpu::{EvictingGovernor, ExternalLease, GpuError, MemoryProbe, ModelId, Pressure};
use ot_engine_playback::backend::{GpuLease, GpuLeases, GpuUse, Refusal};

/// The governor model name every encoding playback session leases under.
pub(crate) const NVENC_MODEL: &str = "nvenc-playback";
/// The governor model name every decode-only playback session leases under.
pub(crate) const NVDEC_MODEL: &str = "nvdec-playback";

#[derive(Debug)]
struct Declared(u64);

impl MemoryProbe for Declared {
    fn bytes(&self) -> Result<u64, GpuError> {
        Ok(self.0)
    }
}

/// Counts open NVENC sessions and leases the memory of every GPU session.
#[derive(Debug)]
pub struct GpuGate {
    governor: Arc<EvictingGovernor>,
    max_nvenc: usize,
    encode_bytes: u64,
    decode_bytes: u64,
    open: Arc<AtomicUsize>,
}

/// An NVENC slot; dropping it frees the slot.
#[derive(Debug)]
struct Slot(Arc<AtomicUsize>);

impl Drop for Slot {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

/// What an open session holds; dropping it frees the memory and the slot.
#[derive(Debug)]
struct Held {
    _slot: Option<Slot>,
    _memory: ExternalLease,
}

impl GpuGate {
    /// A gate over `governor`'s card allowing `max_nvenc` encoding sessions of `encode_bytes`
    /// each, and decode-only sessions of `decode_bytes`.
    #[must_use]
    pub fn new(
        governor: Arc<EvictingGovernor>,
        max_nvenc: u32,
        encode_bytes: u64,
        decode_bytes: u64,
    ) -> Self {
        Self {
            governor,
            max_nvenc: usize::try_from(max_nvenc).unwrap_or(usize::MAX),
            encode_bytes,
            decode_bytes,
            open: Arc::new(AtomicUsize::new(0)),
        }
    }

    /// NVENC sessions open now.
    #[must_use]
    pub fn open_nvenc_sessions(&self) -> usize {
        self.open.load(Ordering::SeqCst)
    }

    fn slot(&self) -> Result<Slot, Refusal> {
        self.open
            .fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| {
                (n < self.max_nvenc).then_some(n + 1)
            })
            .map_err(|_| Refusal::NvencSessions)?;
        Ok(Slot(Arc::clone(&self.open)))
    }

    fn memory(&self, model: &str, bytes: u64) -> Result<ExternalLease, Refusal> {
        if self.governor.pressure(bytes) != Pressure::None {
            return Err(Refusal::Vram);
        }
        self.governor
            .register_external(&ModelId::new(model), bytes, Arc::new(Declared(bytes)))
            .map_err(|_| Refusal::Vram)
    }

    /// A session's lease for `use_`.
    ///
    /// # Errors
    /// [`Refusal::NvencSessions`] when an encoding session is over the limit,
    /// [`Refusal::Vram`] when its memory does not fit as the card is.
    pub fn try_acquire(&self, use_: GpuUse) -> Result<GpuLease, Refusal> {
        let held = match use_ {
            GpuUse::Encode => {
                // From here on the slot is held, so a memory refusal frees it by dropping.
                let slot = self.slot()?;
                Held {
                    _memory: self.memory(NVENC_MODEL, self.encode_bytes)?,
                    _slot: Some(slot),
                }
            }
            GpuUse::Decode => Held {
                _memory: self.memory(NVDEC_MODEL, self.decode_bytes)?,
                _slot: None,
            },
        };
        Ok(Box::new(held))
    }
}

impl GpuLeases for GpuGate {
    fn acquire(&self, use_: GpuUse) -> Result<GpuLease, Refusal> {
        self.try_acquire(use_)
    }
}
