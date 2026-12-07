//! The NVENC admission gate over the real governor on a fake card: the session limit, the VRAM
//! check, and release on drop (plan section 5 item 4).

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::sync::Arc;

use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{EvictingGovernor, Governor, ModelId, Residency, VramBudget};
use ot_engine_server::playback_nvenc::NvencGate;

const MIB: u64 = 1024 * 1024;

fn governor(usable_mb: u64) -> Arc<EvictingGovernor> {
    let budget = VramBudget {
        vram_budget_mb: usable_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    Arc::new(EvictingGovernor::new(budget, Arc::new(FakeProbe::new(64 << 30, 64 << 30))).unwrap())
}

#[test]
fn at_most_the_configured_sessions_are_open_and_a_dropped_one_frees_its_slot() {
    let gate = NvencGate::new(governor(4096), 2, 256 * MIB);
    let first = gate.try_acquire();
    let second = gate.try_acquire();
    assert!(first.is_some() && second.is_some());
    assert_eq!(gate.open_sessions(), 2);
    assert!(gate.try_acquire().is_none(), "the third is over the limit");
    assert_eq!(gate.open_sessions(), 2, "a refusal holds nothing");
    drop(first);
    assert_eq!(gate.open_sessions(), 1);
    assert!(gate.try_acquire().is_some());
}

#[test]
fn a_session_needs_memory_that_fits_without_evicting_anything() {
    let gov = governor(1024);
    let gate = NvencGate::new(Arc::clone(&gov), 4, 256 * MIB);
    // A pinned model takes 900 of the 1024 MiB: 256 more cannot fit, and nothing is
    // evictable.
    let _resident = gov
        .lease_weights(&ModelId::new("parakeet"), 900 * MIB, Residency::Pinned)
        .unwrap();
    assert!(gate.try_acquire().is_none());
    assert_eq!(gate.open_sessions(), 0, "the slot was given back");
}

#[test]
fn the_session_holds_its_memory_until_dropped() {
    let gov = governor(1024);
    let gate = NvencGate::new(Arc::clone(&gov), 4, 400 * MIB);
    let a = gate.try_acquire().unwrap();
    let b = gate.try_acquire().unwrap();
    assert!(
        gate.try_acquire().is_none(),
        "a third 400 MiB does not fit in 1024"
    );
    assert_eq!(gov.snapshot().leased_workspace_bytes, 800 * MIB);
    drop((a, b));
    assert_eq!(gov.snapshot().leased_workspace_bytes, 0);
}
