//! The bindings of `ot-whisper`'s engine-neutral traits to the engine:
//!
//! - [`EngineObserver`]: each encode, decode round and alignment as
//!   `ot_engine_model_*{model="whisper-large-v3-turbo",op}`, each copy as
//!   `ot_engine_{h2d,d2h}_bytes_total{kind}` (the adapter `ot-whisper/tests/model_metrics.rs`
//!   checks against the engine's metrics), the lane's group-steps as
//!   `ot_engine_whisper_lane_group_steps_total{model,kind}` and the device thread's time around
//!   its checks as `ot_engine_whisper_check_seconds{model,phase}`, and how its tune file was
//!   found at load as `ot_engine_tune_file_total{model,outcome}`.
//! - [`CoveredLeases`]: a lane's parts out of the model's resident lease from the card's
//!   registry, so Whisper and the diarization models are counted in one budget.

use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use ot_engine_core::StageName;
use ot_engine_core::metrics::{
    EngineMetrics, ModelLabel, ModelOp as EngineOp, ModelOpLabels, ModelOpPhaseLabels, ModelPhase,
    TuneFileLabels, TuneOutcome, WhisperCheckLabels, WhisperCheckPhase, WhisperStepKind,
    WhisperStepLabels,
};
use ot_engine_core::transfer::{HostMemory, Transfer, TransferKind as EngineKind, TransferMeter};
use ot_whisper::observe::{
    CheckPhase, Direction, Memory, ModelObserver, ModelOp, StepKind, TransferKind,
};
use ot_whisper::residency::{LeasePart, Leases, Refused};
use ot_whisper::tune::Origin;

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
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64, memory: Memory) {
        let kind = match kind {
            TransferKind::Pcm => EngineKind::Pcm,
            TransferKind::Features => EngineKind::Features,
            TransferKind::Tokens => EngineKind::Tokens,
            TransferKind::Alignment => EngineKind::Alignment,
            TransferKind::Weights | TransferKind::Control => EngineKind::Other,
        };
        let memory = match memory {
            Memory::Pinned => HostMemory::Pinned,
            Memory::Pageable => HostMemory::Pageable,
        };
        let stage = StageName::Asr;
        match direction {
            Direction::H2d => self.meter.h2d(
                None,
                Transfer {
                    kind,
                    bytes,
                    mem: memory,
                    stage,
                },
            ),
            Direction::D2h => self.meter.d2h(
                None,
                Transfer {
                    kind,
                    bytes,
                    mem: memory,
                    stage,
                },
            ),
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

    fn group_steps(&self, kind: StepKind, steps: u64) {
        let kind = match kind {
            StepKind::Prompt => WhisperStepKind::Prompt,
            StepKind::Search => WhisperStepKind::Search,
            StepKind::Replay => WhisperStepKind::Replay,
        };
        self.metrics
            .whisper_lane_group_steps
            .get_or_create(&WhisperStepLabels {
                model: self.model,
                kind,
            })
            .inc_by(steps);
    }

    fn tune_file(&self, origin: &Origin) {
        let outcome = match origin {
            Origin::Missing => TuneOutcome::Missing,
            Origin::Loaded(_) => TuneOutcome::Loaded,
            Origin::Stale(_) => TuneOutcome::Stale,
        };
        self.metrics
            .tune_file
            .get_or_create(&TuneFileLabels {
                model: self.model,
                outcome,
            })
            .inc();
    }

    fn check_phase(&self, phase: CheckPhase, seconds: f64) {
        let phase = match phase {
            CheckPhase::WaitGraph => WhisperCheckPhase::WaitGraph,
            CheckPhase::ReadState => WhisperCheckPhase::ReadState,
            CheckPhase::Deliver => WhisperCheckPhase::Deliver,
            CheckPhase::Admit => WhisperCheckPhase::Admit,
            CheckPhase::Encode => WhisperCheckPhase::Encode,
            CheckPhase::Featurise => WhisperCheckPhase::Featurise,
        };
        self.metrics
            .whisper_check_seconds
            .get_or_create(&WhisperCheckLabels {
                model: self.model,
                phase,
            })
            .observe(seconds);
    }
}

/// A model's lane parts carved out of the one lease the card's registry holds for the whole
/// resident model (plan `v080_whisper_loader_and_batch_invariance` section 6.4): the registry
/// leased `ot_whisper::residency::resident_bytes` before the load, evicting other models for all
/// of it, and the lanes are built inside that lease. A part past what is left is refused, which
/// makes `lease_lane` retry once at half the groups.
#[derive(Debug, Clone)]
pub struct CoveredLeases {
    left: Arc<Mutex<u64>>,
}

impl CoveredLeases {
    /// Leases out of `bytes`.
    #[must_use]
    pub fn new(bytes: u64) -> Self {
        Self {
            left: Arc::new(Mutex::new(bytes)),
        }
    }

    /// Bytes not granted now.
    #[must_use]
    pub fn left(&self) -> u64 {
        *lock(&self.left)
    }
}

/// A part granted by [`CoveredLeases`]; dropping it gives its bytes back.
#[derive(Debug)]
pub struct Covered {
    bytes: u64,
    left: Arc<Mutex<u64>>,
}

impl Drop for Covered {
    fn drop(&mut self) {
        *lock(&self.left) += self.bytes;
    }
}

fn lock(left: &Mutex<u64>) -> MutexGuard<'_, u64> {
    left.lock().unwrap_or_else(PoisonError::into_inner)
}

impl Leases for CoveredLeases {
    type Lease = Covered;

    fn lease(&self, part: LeasePart, bytes: u64) -> Result<Covered, Refused> {
        let mut left = lock(&self.left);
        if bytes > *left {
            return Err(Refused {
                part,
                bytes,
                reason: format!("{} bytes of the model's resident lease are left", *left),
            });
        }
        *left -= bytes;
        Ok(Covered {
            bytes,
            left: Arc::clone(&self.left),
        })
    }
}

/// A model outside the card's registry (`NativeResidence::Fixed`: the host lane, or an engine
/// without a card budget): every lease is granted.
#[derive(Debug)]
pub struct Unbudgeted;

impl Leases for Unbudgeted {
    type Lease = ();

    fn lease(&self, _part: LeasePart, _bytes: u64) -> Result<(), Refused> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ot_engine_core::metrics::{WhisperStepKind, WhisperStepLabels};
    use ot_whisper::observe::{CheckPhase, StepKind};

    #[test]
    fn group_steps_and_check_phases_reach_the_model_s_series() {
        let metrics = Arc::new(EngineMetrics::default());
        let model = ModelLabel::WhisperLargeV3Turbo;
        let observer = EngineObserver::new(model, Arc::clone(&metrics));
        observer.group_steps(StepKind::Replay, 5);
        observer.group_steps(StepKind::Replay, 2);
        observer.group_steps(StepKind::Prompt, 1);
        observer.check_phase(CheckPhase::Deliver, 0.25);
        let steps = |kind| {
            metrics
                .whisper_lane_group_steps
                .get_or_create(&WhisperStepLabels { model, kind })
                .get()
        };
        assert_eq!(steps(WhisperStepKind::Replay), 7);
        assert_eq!(steps(WhisperStepKind::Prompt), 1);
        assert_eq!(steps(WhisperStepKind::Search), 0);
        let rendered = metrics.render().unwrap_or_default();
        assert!(
            rendered.contains(
                "ot_engine_whisper_check_seconds_sum{model=\"whisper-large-v3-turbo\",phase=\"deliver\"} 0.25"
            ),
            "{rendered}"
        );
    }
}
