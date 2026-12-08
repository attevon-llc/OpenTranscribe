//! The diarization stage the job pipeline (`crate::jobs`) builds.

use std::sync::Arc;

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_diar::{DiarizationStage, RunnerHandle, SpeakerGender};

/// The diarization stage over `runner`, answering `request_gender` when a gender model is
/// loaded. Used by the job pipeline (`crate::jobs::work`).
pub(crate) fn diarization_stage<X>(
    runner: &RunnerHandle,
    metrics: &Arc<EngineMetrics>,
    gender: Option<SpeakerGender>,
) -> DiarizationStage<X> {
    let stage = DiarizationStage::new(runner.clone(), Arc::clone(metrics));
    match gender {
        Some(g) => stage.with_gender(g),
        None => stage,
    }
}
