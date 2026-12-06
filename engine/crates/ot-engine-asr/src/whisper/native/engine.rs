//! The bindings of `ot-whisper`'s engine-neutral traits to the engine (WN plan section 5.10):
//!
//! - [`EngineObserver`]: each encode, decode round and alignment as
//!   `ot_engine_model_*{model="whisper-large-v3-turbo",op}`, each copy as
//!   `ot_engine_{h2d,d2h}_bytes_total{kind}` (the adapter `ot-whisper/tests/model_metrics.rs`
//!   checks against the engine's metrics).
//! - [`GovernorLeases`]: a lane's parts leased from the engine's one VRAM governor as the model's
//!   workspace, so Whisper and the diarization models are counted in one budget.

use std::sync::Arc;

use ot_engine_core::StageName;
use ot_engine_core::metrics::{
    EngineMetrics, ModelLabel, ModelOp as EngineOp, ModelOpLabels, ModelOpPhaseLabels, ModelPhase,
};
use ot_engine_core::transfer::{HostMemory, TransferKind as EngineKind, TransferMeter};
use ot_engine_gpu::{Governor, Lease, ModelId};
use ot_whisper::observe::{Direction, ModelObserver, ModelOp, TransferKind};
use ot_whisper::residency::{LeasePart, Leases, Refused};

/// `ot-whisper`'s reports as the engine's metrics of one model.
#[derive(Debug)]
pub struct EngineObserver {
    model: ModelLabel,
    metrics: Arc<EngineMetrics>,
    meter: TransferMeter,
}

impl EngineObserver {
    /// An observer reporting as `model`.
    #[must_use]
    pub fn new(model: ModelLabel, metrics: Arc<EngineMetrics>) -> Self {
        Self {
            model,
            meter: TransferMeter::new(Arc::clone(&metrics)),
            metrics,
        }
    }
}

impl ModelObserver for EngineObserver {
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64) {
        let kind = match kind {
            TransferKind::Pcm => EngineKind::Pcm,
            TransferKind::Features => EngineKind::Features,
            TransferKind::Tokens => EngineKind::Tokens,
            TransferKind::Alignment => EngineKind::Alignment,
            TransferKind::Weights | TransferKind::Control => EngineKind::Other,
        };
        // cudarc copies from host vectors: pageable until the lane stages through the pool.
        let (memory, stage) = (HostMemory::Pageable, StageName::Asr);
        match direction {
            Direction::H2d => self.meter.h2d(None, kind, bytes, memory, stage),
            Direction::D2h => self.meter.d2h(None, kind, bytes, memory, stage),
        }
    }

    #[expect(
        clippy::cast_precision_loss,
        reason = "a batch is a handful of windows"
    )]
    fn exec(&self, op: ModelOp, items: usize, seconds: f64) {
        let op = match op {
            ModelOp::Encode => EngineOp::Encode,
            ModelOp::Decode => EngineOp::Decode,
            ModelOp::Align => EngineOp::Align,
        };
        let model = self.model;
        let m = &self.metrics;
        m.model_compute_seconds
            .get_or_create(&ModelOpPhaseLabels {
                model,
                op,
                phase: ModelPhase::Infer,
            })
            .observe(seconds);
        let labels = ModelOpLabels { model, op };
        m.model_batch_size
            .get_or_create(&labels)
            .observe(items as f64);
        m.model_exec_count.get_or_create(&labels).inc();
        m.model_inference_count
            .get_or_create(&labels)
            .inc_by(u64::try_from(items).unwrap_or(u64::MAX));
    }
}

/// A model's leases from the engine's governor: every lane part is workspace of `model`.
pub struct GovernorLeases {
    /// The governor.
    pub governor: Arc<dyn Governor>,
    /// The model the leases are booked to.
    pub model: ModelId,
}

impl std::fmt::Debug for GovernorLeases {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GovernorLeases")
            .field("model", &self.model)
            .finish_non_exhaustive()
    }
}

impl Leases for GovernorLeases {
    type Lease = Lease;

    fn lease(&self, part: LeasePart, bytes: u64) -> Result<Lease, Refused> {
        self.governor
            .lease_workspace(&self.model, bytes)
            .map_err(|e| Refused {
                part,
                bytes,
                reason: e.to_string(),
            })
    }
}

/// No governor (the host lane, or an engine without a card budget): every lease is granted.
#[derive(Debug)]
pub struct Unbudgeted;

impl Leases for Unbudgeted {
    type Lease = ();

    fn lease(&self, _part: LeasePart, _bytes: u64) -> Result<(), Refused> {
        Ok(())
    }
}
