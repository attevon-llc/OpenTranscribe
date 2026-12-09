//! A unit's workspace on a resident model takes idle models' room before it is refused, and a
//! refusal is a retryable busy answer. REALAPP bug 1 (RTX 3080 Ti, 2026-12-09 00:00:30): a
//! Parakeet job failed with `no workspace for a 1-item unit of parakeet-tdt-0_6b-v3; batch class
//! cap is now 1` (wired as UNAVAILABLE, so the backend failed the file) while idle tiny.en, the
//! embedder and turbo held the card inside their minimum residency.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use common::{MIB, World};
use ot_engine_core::{EngineError, RejectReason};
use ot_engine_gpu::{Clock, ModelId, ModelState, RegistryError, Residency, RunError};

/// REALAPP 00:00:30: Parakeet loaded beside idle tiny.en and turbo (just used for language ID),
/// with 100 MiB left; its unit's workspace takes an idle model's room instead of failing.
#[test]
fn a_unit_s_workspace_evicts_idle_models_inside_their_minimum_residency() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model("speakrs", Residency::Pinned, 4_200, 1);
    // Loads of 60 s keep each idle model inside the 120 s minimum residency and its hold.
    w.model("tiny", Residency::Lazy, 900, 60);
    w.model("turbo", Residency::Lazy, 3_000, 60);
    w.model("parakeet", Residency::Lazy, 1_800, 1);
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    w.load("tiny").unwrap_or_else(|e| unreachable!("{e}"));
    w.load("turbo").unwrap_or_else(|e| unreachable!("{e}"));
    let handle = w
        .reg
        .acquire(&ModelId::new("parakeet"), w.clock.now())
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.gov.available_bytes(), 100 * MIB);
    let ran: Result<(), RunError<String>> = w.reg.run_unit(&handle, 2, |_, ws| {
        assert_eq!(ws.bytes(), 200 * MIB);
        Ok(())
    });
    ran.unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(
        w.state("tiny"),
        Some(ModelState::Absent),
        "the least recent"
    );
    assert_eq!(w.state("turbo"), Some(ModelState::Ready));
}

/// With nothing idle left to give back, a unit that finds no workspace is a retryable busy
/// answer on the wire (RESOURCE_EXHAUSTED, device bytes), never UNAVAILABLE.
#[test]
fn a_unit_with_no_workspace_and_nothing_idle_is_a_retryable_busy_answer() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model("speakrs", Residency::Pinned, 8_150, 1);
    w.model("parakeet", Residency::Lazy, 1_800, 1);
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    let handle = w
        .reg
        .acquire(&ModelId::new("parakeet"), w.clock.now())
        .unwrap_or_else(|e| unreachable!("{e}"));
    let ran: Result<(), RunError<String>> = w.reg.run_unit(&handle, 1, |_, _| Ok(()));
    match ran {
        Err(RunError::Registry(e @ RegistryError::Shrink { .. })) => assert!(
            matches!(
                EngineError::from(e),
                EngineError::ResourceExhausted {
                    reason: RejectReason::DeviceBytes,
                    ..
                }
            ),
            "a retryable busy answer"
        ),
        other => panic!("expected Shrink, got {other:?}"),
    }
}
