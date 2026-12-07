//! The GPU playback admission gate over the real governor on a fake card: the NVENC session
//! limit, the VRAM check of encoding and decode-only sessions, the refusal reasons, and release
//! on drop (plan section 5 item 4).

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::sync::Arc;

use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{EvictingGovernor, Governor, ModelId, Residency, VramBudget};
use ot_engine_playback::backend::{GpuUse, Refusal};
use ot_engine_server::playback_gpu::GpuGate;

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
    let gate = GpuGate::new(governor(4096), 2, 256 * MIB, 128 * MIB);
    let first = gate.try_acquire(GpuUse::Encode);
    let second = gate.try_acquire(GpuUse::Encode);
    assert!(first.is_ok() && second.is_ok());
    assert_eq!(gate.open_nvenc_sessions(), 2);
    assert_eq!(
        gate.try_acquire(GpuUse::Encode).err(),
        Some(Refusal::NvencSessions),
        "the third is over the limit"
    );
    assert_eq!(gate.open_nvenc_sessions(), 2, "a refusal holds nothing");
    let decode = gate.try_acquire(GpuUse::Decode);
    assert!(decode.is_ok(), "a decode-only session needs no NVENC slot");
    assert_eq!(gate.open_nvenc_sessions(), 2);
    drop(first);
    assert_eq!(gate.open_nvenc_sessions(), 1);
    assert!(gate.try_acquire(GpuUse::Encode).is_ok());
}

#[test]
fn a_session_needs_memory_that_fits_without_evicting_anything() {
    let gov = governor(1024);
    let gate = GpuGate::new(Arc::clone(&gov), 4, 256 * MIB, 64 * MIB);
    // A pinned model takes 900 of the 1024 MiB: 256 more cannot fit, and nothing is
    // evictable.
    let _resident = gov
        .lease_weights(&ModelId::new("parakeet"), 900 * MIB, Residency::Pinned)
        .unwrap();
    assert_eq!(gate.try_acquire(GpuUse::Encode).err(), Some(Refusal::Vram));
    assert_eq!(gate.open_nvenc_sessions(), 0, "the slot was given back");
    assert!(
        gate.try_acquire(GpuUse::Decode).is_ok(),
        "64 MiB of decode surfaces still fit"
    );
    let _decode = gate.try_acquire(GpuUse::Decode).unwrap();
    assert_eq!(
        gate.try_acquire(GpuUse::Decode).err(),
        Some(Refusal::Vram),
        "900 + 64 + 64 MiB leave no room for another 64 without evicting"
    );
}

#[test]
fn the_session_holds_its_memory_until_dropped() {
    let gov = governor(1024);
    let gate = GpuGate::new(Arc::clone(&gov), 4, 400 * MIB, 100 * MIB);
    let a = gate.try_acquire(GpuUse::Encode).unwrap();
    let b = gate.try_acquire(GpuUse::Encode).unwrap();
    assert_eq!(
        gate.try_acquire(GpuUse::Encode).err(),
        Some(Refusal::Vram),
        "a third 400 MiB does not fit in 1024"
    );
    let c = gate.try_acquire(GpuUse::Decode).unwrap();
    assert_eq!(gov.snapshot().leased_workspace_bytes, 900 * MIB);
    drop((a, b, c));
    assert_eq!(gov.snapshot().leased_workspace_bytes, 0);
}
