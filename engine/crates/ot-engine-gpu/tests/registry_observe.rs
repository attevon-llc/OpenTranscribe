//! What the registry tells the metrics and the device about loads and unloads: the load time,
//! the wait for room, each eviction with its reason, and the trim of the memory pool after every
//! unload (the real-app run of 2026-12-08 kept 3.1 GB after the idle reaper unloaded three
//! models, and logged no Parakeet or Nemotron load at all).

mod common;

use std::sync::Arc;
use std::time::Duration;

use common::{GIB, MIB, SECOND, World};
use ot_engine_gpu::fake::{FakeProbe, ManualClock, ModelEvent, RecordingEvents};
use ot_engine_gpu::{
    Clock, EvictReason, EvictingGovernor, Governor, Lease, LoadError, LoadedModel, ModelId,
    ModelLoader, ModelRegistry, ModelSpec, ModelState, PoolStats, RegistrySettings, Residency,
    RunError, VramBudget,
};

fn has(w: &World, event: &ModelEvent) -> bool {
    w.events.events().contains(event)
}

#[test]
fn a_load_reports_its_time_and_its_wait() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 4_000, 3);
    w.load("a").unwrap();
    assert!(has(&w, &ModelEvent::LoadTook("a".into(), 3 * SECOND)));
    assert!(has(&w, &ModelEvent::Waited("a".into(), Duration::ZERO)));
}

#[test]
fn an_eviction_for_room_is_counted_and_the_wait_before_it_reported() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 1);
    w.model("b", Residency::Lazy, 6_000, 1);
    w.load("a").unwrap();
    let since = w.clock.now();
    assert!(w.reg.acquire(&ModelId::new("b"), since).is_err());
    // Past `admission.load_wait_s` (30 s) the idle model's minimum residency is lifted.
    w.clock.advance(31 * SECOND);
    drop(w.reg.acquire(&ModelId::new("b"), since).unwrap());
    assert!(has(&w, &ModelEvent::Evicted("a".into(), EvictReason::Room)));
    assert_eq!(w.state("a"), Some(ModelState::Absent));
    assert_eq!(w.gov.available_bytes(), 4_000 * MIB);
    assert!(w.log().contains(&"unload a".to_owned()));
    assert!(has(&w, &ModelEvent::Waited("b".into(), 31 * SECOND)));
}

/// A loader of one 4 000 MiB model that loads and unloads at once.
struct Instant4G;

impl ModelLoader for Instant4G {
    fn weights_bytes(&self) -> u64 {
        4_000 * MIB
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(common::FakeModel))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {}
}

#[test]
fn an_idle_unload_is_counted_and_trims_the_pool() {
    let clock = Arc::new(ManualClock::default());
    let events = Arc::new(RecordingEvents::default());
    let probe = Arc::new(FakeProbe::new(64 * GIB, 64 * GIB));
    let budget = VramBudget {
        vram_budget_mb: 10_000,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let gov = Arc::new(
        EvictingGovernor::new(budget, Arc::clone(&probe) as _)
            .unwrap()
            .with_events(Arc::clone(&events) as _),
    );
    let settings = RegistrySettings {
        min_residency: 120 * SECOND,
        load_wait: 30 * SECOND,
        load_order: Vec::new(),
    };
    let reg = ModelRegistry::new(Arc::clone(&gov), Arc::clone(&clock) as _, settings);
    let idle = ModelId::new("idle");
    reg.register(ModelSpec {
        id: idle.clone(),
        residency: Residency::Lazy,
        loader: Arc::new(Instant4G),
    })
    .unwrap();
    drop(reg.acquire(&idle, clock.now()).unwrap());
    // The model's frees went back to the pool, which still holds them from the device.
    probe.set_pool(PoolStats {
        used_bytes: 100 * MIB,
        used_high_bytes: 4_100 * MIB,
        reserved_bytes: 3_200 * MIB,
    });
    let before = probe.releases();
    clock.advance(300 * SECOND);
    assert_eq!(reg.evict_idle(300 * SECOND), [idle]);
    assert!(
        events
            .events()
            .contains(&ModelEvent::Evicted("idle".into(), EvictReason::Idle))
    );
    assert_eq!(probe.releases(), before + 1);
    assert_eq!(
        gov.snapshot().pool.map(|p| p.reserved_bytes),
        Some(100 * MIB)
    );
}

#[test]
fn an_eviction_for_a_workspace_is_counted_as_such() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 4_000, 1);
    w.model("b", Residency::Lazy, 4_000, 1);
    w.load("a").unwrap();
    let handle = w.reg.acquire(&ModelId::new("b"), w.clock.now()).unwrap();
    w.clock.advance(300 * SECOND);
    // 8 000 of 10 000 MiB leased; a 30-item unit of "b" needs 3 000: "a" goes.
    let ran: Result<(), RunError<String>> = w.reg.run_unit(&handle, 30, |_, _| Ok(()));
    ran.unwrap();
    assert!(has(
        &w,
        &ModelEvent::Evicted("a".into(), EvictReason::Workspace)
    ));
}
