//! What a model really takes of the card, read where it can be known: after the jobs it runs.
//!
//! speakrs allocates its arenas as audio flows through it, so the memory right after the load
//! and its one-chunk warm-up is far under the peak: GPUM measured 738 MiB there, 2082 MiB after a
//! 17-minute file and 2214 MiB after a 66-minute one, against a lease of 2593 MiB. The load-time
//! comparison advised a lease 1.4 GiB too small on every start. [`LeaseWatch`] wraps a backend and
//! keeps the high-water mark of the memory taken since before the load, read after every call, and
//! reports each new mark to a [`LeasePeakSink`].
//!
//! The card's free memory also falls when another model on the same governor loads after this
//! one (Whisper, the text encoders, Parakeet). Charging that to speakrs read 4,474,601,472 B
//! "taken" against its 2,718,957,568 B lease on a full engine, an over-lease that was the other
//! models' leases. [`LeaseWatch::excluding_other_leases`] subtracts what the governor's other
//! leases grew by since the watch began; what nobody leases (the gender classifier, the CUDA
//! context, other processes) still counts.

use std::sync::Arc;

use ot_engine_gpu::{Governor, ModelId, VramProbe};

use crate::backend::{DiarBackend, DiarCapabilities, Finisher};
use crate::error::DiarError;
use crate::live::{LocalActivity, MaskedItem};
use crate::types::{DiarInput, Vector};

/// A taking above the lease by more than this share is worth a warning; less is inside the
/// headroom.
const OVERRUN_SHARE: u64 = 10;

/// The high-water mark of what a model has taken, against what it leased.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LeasePeak {
    /// Device memory taken since before the model loaded, bytes: the card's free memory then
    /// minus its lowest free memory since, less what other models' leases grew by when the
    /// watch knows the governor (other processes' and unleased allocations count).
    pub taken_bytes: u64,
    /// Bytes leased for the model, weights and workspace.
    pub leased_bytes: u64,
}

impl LeasePeak {
    /// Taken minus leased; negative when the model has taken less than its lease.
    #[must_use]
    pub fn error_bytes(&self) -> i64 {
        let taken = i64::try_from(self.taken_bytes).unwrap_or(i64::MAX);
        let leased = i64::try_from(self.leased_bytes).unwrap_or(i64::MAX);
        taken.saturating_sub(leased)
    }

    /// Whether the model has taken meaningfully more than it leased. A taking under the lease is
    /// not advice to shrink it: the arenas grow with the longest recording still to come.
    #[must_use]
    pub fn overruns(&self) -> bool {
        self.taken_bytes
            > self
                .leased_bytes
                .saturating_add(self.leased_bytes / OVERRUN_SHARE)
    }
}

/// Where the high-water marks go (the engine exports them as a gauge and warns on an overrun).
pub trait LeasePeakSink: Send + Sync {
    /// The model has taken more than it ever has before.
    fn peak(&self, peak: LeasePeak);
}

/// Where the card was before the model loaded, and how to read it now.
struct Reading {
    probe: Arc<dyn VramProbe>,
    free_before_load: u64,
    others: Option<OtherLeases>,
}

/// The leases the other models on the governor hold, and their sum when the watch began.
struct OtherLeases {
    governor: Arc<dyn Governor>,
    own: ModelId,
    at_start: u64,
}

impl OtherLeases {
    fn now(&self) -> u64 {
        self.governor
            .snapshot()
            .leases
            .iter()
            .filter(|l| l.model != self.own)
            .map(|l| l.bytes)
            .sum()
    }
}

/// A [`DiarBackend`] that reports its inner backend's high-water mark of device memory.
pub struct LeaseWatch<B> {
    inner: B,
    reading: Option<Reading>,
    leased_bytes: u64,
    high_water: u64,
    sink: Arc<dyn LeasePeakSink>,
}

impl<B> std::fmt::Debug for LeaseWatch<B> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LeaseWatch")
            .field("leased_bytes", &self.leased_bytes)
            .field("high_water", &self.high_water)
            .field("watching_card", &self.reading.is_some())
            .finish_non_exhaustive()
    }
}

impl<B: DiarBackend> LeaseWatch<B> {
    /// Watches `inner`. `card` is the probe and the free memory it reported before the model
    /// loaded; `None` (a CPU mode, or a probe that could not be read) watches nothing.
    pub fn new(
        inner: B,
        card: Option<(Arc<dyn VramProbe>, u64)>,
        leased_bytes: u64,
        sink: Arc<dyn LeasePeakSink>,
    ) -> Self {
        Self {
            inner,
            reading: card.map(|(probe, free_before_load)| Reading {
                probe,
                free_before_load,
                others: None,
            }),
            leased_bytes,
            high_water: 0,
            sink,
        }
    }

    /// Does not charge this model with what the other models leasing from `governor` (all but
    /// `own`) lease after this call: their leases are their own accounting.
    #[must_use]
    pub fn excluding_other_leases(mut self, governor: Arc<dyn Governor>, own: ModelId) -> Self {
        if let Some(reading) = &mut self.reading {
            let mut others = OtherLeases {
                governor,
                own,
                at_start: 0,
            };
            others.at_start = others.now();
            reading.others = Some(others);
        }
        self
    }

    fn observe(&mut self) {
        let Some(reading) = &self.reading else { return };
        let Ok((free, _total)) = reading.probe.mem_info() else {
            return;
        };
        let grown = reading
            .others
            .as_ref()
            .map_or(0, |o| o.now().saturating_sub(o.at_start));
        let taken = reading
            .free_before_load
            .saturating_sub(free)
            .saturating_sub(grown);
        if taken > self.high_water {
            self.high_water = taken;
            self.sink.peak(LeasePeak {
                taken_bytes: taken,
                leased_bytes: self.leased_bytes,
            });
        }
    }
}

impl<B: DiarBackend> DiarBackend for LeaseWatch<B> {
    type Inference = B::Inference;

    fn capabilities(&self) -> &DiarCapabilities {
        self.inner.capabilities()
    }

    fn infer(&mut self, inputs: &[DiarInput<'_>]) -> Vec<Result<Self::Inference, DiarError>> {
        let out = self.inner.infer(inputs);
        self.observe();
        out
    }

    fn embed(&mut self, windows: &[&[f32]]) -> Vec<Result<Vector, DiarError>> {
        let out = self.inner.embed(windows);
        self.observe();
        out
    }

    fn segment(&mut self, windows: &[&[f32]]) -> Vec<Result<LocalActivity, DiarError>> {
        let out = self.inner.segment(windows);
        self.observe();
        out
    }

    fn embed_masked(
        &mut self,
        windows: &[&[f32]],
        items: &[MaskedItem],
    ) -> Vec<Result<Vector, DiarError>> {
        let out = self.inner.embed_masked(windows, items);
        self.observe();
        out
    }

    fn finisher(&self) -> Arc<dyn Finisher<Self::Inference>> {
        self.inner.finisher()
    }
}
