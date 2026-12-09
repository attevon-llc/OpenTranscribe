//! Device memory that runs out under a window is a retryable busy answer on the wire.
//!
//! REALAPP bug 1 (RTX 3080 Ti, 2026-12-09 00:00:30): two Parakeet uploads failed with
//! `EngineUnavailableError: unavailable: out of device memory: no workspace for a 1-item unit of
//! parakeet-tdt-0_6b-v3; batch class cap is now 1`. UNAVAILABLE is the backend's
//! infrastructure requeue (`Outcome.REQUEUE_INFRA`, its own small budget): it requeued twice
//! within 0.5 s and marked the file failed. RESOURCE_EXHAUSTED with a delay is
//! `Outcome.RETRY_LATER`, which backs off (backend/app/engine_client/errors.py).

use ot_engine_asr::AsrError;
use ot_engine_core::{EngineError, RejectReason};
use ot_engine_gpu::{ModelId, RegistryError};

fn busy_on_device_bytes(e: &EngineError) -> bool {
    matches!(
        e,
        EngineError::ResourceExhausted {
            reason: RejectReason::DeviceBytes,
            retry_after,
        } if !retry_after.is_zero()
    )
}

#[test]
fn a_unit_with_no_workspace_is_a_retryable_busy_answer() {
    let shrink = RegistryError::Shrink {
        model: ModelId::new("parakeet-tdt-0_6b-v3"),
        class: 1,
        class_cap: 1,
    };
    let wire = EngineError::from(AsrError::from(shrink));
    assert!(busy_on_device_bytes(&wire), "{wire:?}");
}

#[test]
fn a_unit_out_of_memory_twice_is_a_retryable_busy_answer() {
    let twice = RegistryError::UnitOutOfMemory {
        model: ModelId::new("parakeet-tdt-0_6b-v3"),
        class: 4,
    };
    let wire = EngineError::from(AsrError::from(twice));
    assert!(busy_on_device_bytes(&wire), "{wire:?}");
}

#[test]
fn a_slice_the_device_refused_is_a_retryable_busy_answer() {
    let wire = EngineError::from(AsrError::Oom("cudaMalloc".into()));
    assert!(busy_on_device_bytes(&wire), "{wire:?}");
    assert!(wire.retryable());
}
