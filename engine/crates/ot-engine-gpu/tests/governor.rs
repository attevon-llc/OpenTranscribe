//! The evicting governor on a fake probe and a fake NVML. The original
//! ledger tests run against it too, in `ledger.rs`.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_gpu::fake::{FakeMemoryProbe, FakeNvml, FakeProbe, ModelEvent, RecordingEvents};
use ot_engine_gpu::nvml::{NvmlDeviceInfo, NvmlReading};
use ot_engine_gpu::{
    EvictingGovernor, Governor, GpuIdentity, GpuMetricsSink, GpuSample, ModelId, NvmlSampler,
    NvmlSource, PoolStats, Pressure, Residency, VramBudget, VramError,
};

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;
const UUID: &str = "GPU-0a1b2c3d-0000-1111-2222-333344445555";

/// 11 200 MiB budget, 1 000 headroom, 2 000 reserved for another process: 8 200 MiB usable.
fn budget() -> VramBudget {
    VramBudget {
        vram_budget_mb: 11_200,
        headroom_mb: 1_000,
        reserved_external_mb: 2_000,
        pcm_arena_mb: 0,
    }
}

fn governor() -> Result<EvictingGovernor, VramError> {
    EvictingGovernor::new(budget(), Arc::new(FakeProbe::new(64 * GIB, 64 * GIB)))
}

struct NoSink;
impl GpuMetricsSink for NoSink {
    fn record(&self, _sample: &GpuSample) {}
}

#[test]
fn external_process_memory_reduces_budget() {
    let nvml = Arc::new(FakeNvml::new(vec![NvmlDeviceInfo {
        name: "NVIDIA GeForce RTX 3080 Ti".to_owned(),
        uuid: UUID.to_owned(),
        total_bytes: 12_288 * MIB,
        compute_capability: (8, 6),
    }]));
    let identity = GpuIdentity::query(Some(nvml.as_ref() as &dyn NvmlSource), UUID)
        .unwrap()
        .unwrap();
    let gov = Arc::new(governor().unwrap());
    let sampler = NvmlSampler::new(
        Arc::clone(&nvml) as Arc<dyn NvmlSource>,
        &identity,
        Arc::clone(&gov) as Arc<dyn Governor>,
        Arc::new(NoSink),
        Duration::from_secs(1),
    );
    let m = ModelId::new("whisper-large-v3-turbo");

    // Others hold 1 500 MiB, inside the 2 000 reserved: the budget is untouched.
    nvml.set_reading(NvmlReading {
        used_bytes: 2_000 * MIB,
        total_bytes: 12_288 * MIB,
        utilization_percent: 0,
        own_bytes: Some(500 * MIB),
    });
    sampler.sample_once().unwrap();
    assert_eq!(gov.effective_budget(), 8_200 * MIB);

    // Others now hold 5 000 MiB: 3 000 beyond the reservation come off the budget.
    nvml.set_reading(NvmlReading {
        used_bytes: 5_500 * MIB,
        total_bytes: 12_288 * MIB,
        utilization_percent: 0,
        own_bytes: Some(500 * MIB),
    });
    sampler.sample_once().unwrap();
    assert_eq!(gov.effective_budget(), 5_200 * MIB);
    assert_eq!(gov.snapshot().usable_bytes, 5_200 * MIB);
    match gov.lease_weights(&m, 6_000 * MIB, Residency::Lazy) {
        Err(VramError::OverBudget { usable, .. }) => assert_eq!(usable, 5_200 * MIB),
        other => panic!("expected OverBudget, got {other:?}"),
    }
    assert!(gov.lease_weights(&m, 5_200 * MIB, Residency::Lazy).is_ok());
}

#[test]
fn leases_balance_to_zero_after_drop() {
    let gov = governor().unwrap();
    let a = ModelId::new("a");
    let b = ModelId::new("b");
    let probe = Arc::new(FakeMemoryProbe::new(0));
    let leases = (
        gov.lease_weights(&a, 1_000 * MIB, Residency::Pinned)
            .unwrap(),
        gov.lease_workspace(&a, 500 * MIB).unwrap(),
        gov.lease_weights(&b, 2_000 * MIB, Residency::Lazy).unwrap(),
        gov.register_external(&b, 700 * MIB, probe).unwrap(),
    );
    assert_eq!(gov.snapshot().leased_bytes(), 4_200 * MIB);
    assert_eq!(gov.available_bytes(), 4_000 * MIB);
    drop(leases);
    let s = gov.snapshot();
    assert_eq!(s.leased_bytes(), 0);
    assert!(s.leases.is_empty());
    assert_eq!(gov.available_bytes(), gov.effective_budget());
}

#[test]
fn overrun_shrinks_class_cap() {
    let events = Arc::new(RecordingEvents::default());
    let gov = governor().unwrap().with_events(Arc::clone(&events) as _);
    let m = ModelId::new("whisper-large-v3-turbo");
    let probe = Arc::new(FakeMemoryProbe::new(1_050 * MIB));
    let ext = gov
        .register_external(&m, 1_000 * MIB, Arc::clone(&probe) as _)
        .unwrap();
    let cap = gov.class_cap(&m);

    // Five per cent over: within the 10% the declaration allows.
    assert_eq!(ext.check(16).unwrap(), None);
    assert_eq!(cap.get(), u32::MAX);
    assert!(events.events().is_empty());

    probe.set(1_200 * MIB);
    let overrun = ext.check(16).unwrap().unwrap();
    assert_eq!(
        (overrun.measured, overrun.declared, overrun.class_cap),
        (1_200 * MIB, 1_000 * MIB, 8)
    );
    assert_eq!(cap.get(), 8);
    assert_eq!(
        events.events(),
        [ModelEvent::Overrun("whisper-large-v3-turbo".to_owned())]
    );
}

#[test]
fn pressure_separates_eviction_from_shrinking() {
    let gov = governor().unwrap();
    let pinned = ModelId::new("speakrs-community1");
    let lazy = ModelId::new("whisper-large-v3");
    let _p = gov
        .lease_weights(&pinned, 3_000 * MIB, Residency::Pinned)
        .unwrap();
    let _l = gov
        .lease_weights(&lazy, 3_000 * MIB, Residency::Lazy)
        .unwrap();
    let _w = gov.lease_workspace(&pinned, 1_000 * MIB).unwrap();
    let _x = gov
        .register_external(&pinned, 1_000 * MIB, Arc::new(FakeMemoryProbe::new(0)))
        .unwrap();
    // 8 000 of 8 200 MiB leased; 4 000 of it is evictable (the lazy weights and the
    // workspace; neither pinned weights nor an external allocator's lease).
    assert_eq!(gov.pressure(200 * MIB), Pressure::None);
    assert_eq!(gov.pressure(4_200 * MIB), Pressure::Evict);
    assert_eq!(gov.pressure(4_201 * MIB), Pressure::Shrink);
}

/// A shared arena (the text encoders' activations) counts against the budget like any lease,
/// but no eviction can give it back, so it is never counted as evictable: a request it leaves
/// no room for is a shrink, not an eviction that frees nothing.
#[test]
fn a_fixed_lease_counts_against_the_budget_but_is_never_evictable() {
    let gov = governor().unwrap();
    let arena = gov
        .lease_fixed(&ModelId::new("encoder-arena"), 6_000 * MIB)
        .unwrap();
    assert_eq!(gov.available_bytes(), 2_200 * MIB);
    assert_eq!(gov.pressure(2_000 * MIB), Pressure::None);
    assert_eq!(gov.pressure(2_201 * MIB), Pressure::Shrink);
    assert_eq!(gov.snapshot().leased_workspace_bytes, 6_000 * MIB);
    drop(arena);
    assert_eq!(gov.available_bytes(), 8_200 * MIB);
}

/// Inside a container NVML lists no own PID. What the process's memory pool holds beyond its
/// leases (a freed block it kept, an overrun) is its own, not another process's: counting it as
/// external took it off the budget a second time.
#[test]
fn own_unleased_pool_memory_is_not_external() {
    let nvml = Arc::new(FakeNvml::new(vec![NvmlDeviceInfo {
        name: "NVIDIA GeForce RTX 3080 Ti".to_owned(),
        uuid: UUID.to_owned(),
        total_bytes: 12_288 * MIB,
        compute_capability: (8, 6),
    }]));
    let identity = GpuIdentity::query(Some(nvml.as_ref() as &dyn NvmlSource), UUID)
        .unwrap()
        .unwrap();
    let probe = Arc::new(FakeProbe::new(64 * GIB, 64 * GIB));
    let gov = Arc::new(EvictingGovernor::new(budget(), Arc::clone(&probe) as _).unwrap());
    let sampler = NvmlSampler::new(
        Arc::clone(&nvml) as Arc<dyn NvmlSource>,
        &identity,
        Arc::clone(&gov) as Arc<dyn Governor>,
        Arc::new(NoSink),
        Duration::from_secs(1),
    )
    .with_context_bytes(400 * MIB);
    let _weights = gov
        .lease_weights(&ModelId::new("a"), 1_000 * MIB, Residency::Lazy)
        .unwrap();
    probe.set_pool(PoolStats {
        used_bytes: 1_200 * MIB,
        used_high_bytes: 4_000 * MIB,
        reserved_bytes: 3_000 * MIB,
    });
    // 4 500 used on the card: 3 000 pool + 400 context are ours, 1 100 another process's.
    nvml.set_reading(NvmlReading {
        used_bytes: 4_500 * MIB,
        total_bytes: 12_288 * MIB,
        utilization_percent: 0,
        own_bytes: None,
    });
    let sample = sampler.sample_once().unwrap();
    assert_eq!(sample.external_bytes, 1_100 * MIB);
    assert_eq!(
        (
            sample.pool_used_bytes,
            sample.pool_used_high_bytes,
            sample.pool_reserved_bytes
        ),
        (1_200 * MIB, 4_000 * MIB, 3_000 * MIB)
    );
    // Within the 2 000 reserved for other processes: the budget is untouched.
    assert_eq!(gov.effective_budget(), 8_200 * MIB);
}
