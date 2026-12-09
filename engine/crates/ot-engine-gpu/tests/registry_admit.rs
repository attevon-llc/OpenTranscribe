//! A model that can never be held under the budget is refused at admission, with the figures,
//! instead of after `admission.load_wait_s` as a queue-full answer with nothing in the log
//! (GPUM, 2026-12-06: a 7000 MiB budget, speakrs pinned, and Whisper needing 3167 MiB more).

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use common::{MIB, SECOND, World};
use ot_engine_core::{Class, EngineError};
use ot_engine_gpu::{Clock, Governor, ModelId, RegistryError, Residency};

fn world_with_pinned_diar_and_lazy(lazy_mib: u64) -> World {
    let w = World::new(&[]).unwrap();
    w.model_as("diar", Class::Bulk, Residency::Pinned, (4_000, 1));
    w.model_as(
        "whisper",
        Class::Interactive,
        Residency::Lazy,
        (lazy_mib, 1),
    );
    w.reg.load_pinned().unwrap();
    w
}

#[test]
fn a_model_that_cannot_fit_beside_the_pinned_ones_is_refused_with_the_figures() {
    // 4 000 pinned + 6 500 lazy > the 10 000 MiB budget, whatever is evicted.
    let w = world_with_pinned_diar_and_lazy(6_500);
    let err = w.reg.admit(&ModelId::new("whisper")).unwrap_err();
    let RegistryError::NoRoom { model, room } = &err else {
        panic!("expected NoRoom, got {err:?}");
    };
    assert_eq!(model.as_str(), "whisper");
    assert_eq!(room.need_bytes, 6_500 * MIB);
    assert_eq!(room.budget_bytes, 10_000 * MIB);
    assert_eq!(room.leased_bytes, 4_000 * MIB);
    let text = err.to_string();
    for figure in ["6500 MiB", "10000 MiB", "4000 MiB"] {
        assert!(text.contains(figure), "{figure} missing from: {text}");
    }
    // The client sees that the model can never fit, an answer no retry changes (the R6a run
    // retried a device-memory refusal for three hours), with the figures.
    let refused = EngineError::from(err);
    assert!(
        matches!(&refused, EngineError::ExceedsVramBudget(text) if text.contains("6500 MiB")),
        "{refused:?}"
    );
    assert!(!refused.retryable());
}

#[test]
fn a_model_that_fits_is_admitted_and_so_is_one_already_on_the_card() {
    let w = world_with_pinned_diar_and_lazy(5_000);
    w.reg.admit(&ModelId::new("whisper")).unwrap();
    w.load("whisper").unwrap();
    w.reg.admit(&ModelId::new("whisper")).unwrap();
    assert!(matches!(
        w.reg.admit(&ModelId::new("nobody")),
        Err(RegistryError::Unknown(_))
    ));
}

#[test]
fn another_process_holding_memory_is_a_wait_not_a_refusal() {
    // Fits under the profile's budget; only the other process's 3 000 MiB stops it for now.
    let w = world_with_pinned_diar_and_lazy(5_500);
    w.gov.observe_external(3_000 * MIB);
    w.reg.admit(&ModelId::new("whisper")).unwrap();
}

#[test]
fn a_load_that_waited_out_its_time_says_why_in_figures() {
    let w = world_with_pinned_diar_and_lazy(5_500);
    w.gov.observe_external(3_000 * MIB);
    let since = w.clock.now();
    w.clock.advance(31 * SECOND);
    let err = w.reg.acquire(&ModelId::new("whisper"), since).unwrap_err();
    assert!(
        matches!(err, RegistryError::ResourceExhausted { .. }),
        "{err:?}"
    );
    let text = err.to_string();
    for figure in ["5500 MiB", "10000 MiB", "7000 MiB", "4000 MiB"] {
        assert!(text.contains(figure), "{figure} missing from: {text}");
    }
}

/// A load of a model that can never fit is refused at once with the figures, not after
/// `admission.load_wait_s` as a retry-later answer: the job fails with an answer no retry changes.
#[test]
fn a_load_that_can_never_fit_is_refused_at_once_not_after_the_wait() {
    let w = world_with_pinned_diar_and_lazy(6_500);
    let err = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap_err();
    assert!(matches!(err, RegistryError::NoRoom { .. }), "{err:?}");
    assert!(!EngineError::from(err).retryable());
    assert_eq!(
        w.reg.state(&ModelId::new("whisper")),
        Some(ot_engine_gpu::ModelState::Absent)
    );
}
