//! The model registry's load / evict policy on fake loaders, a fake probe and a manual clock
//! (wave-2 plan section 5.4; policy in section 3.2).

use std::any::Any;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_core::{Class, EngineError, RejectReason};
use ot_engine_gpu::fake::{FakeProbe, ManualClock, ModelEvent, RecordingEvents};
use ot_engine_gpu::{
    Clock, EvictingGovernor, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelRegistry,
    ModelSpec, ModelState, RegistryError, RegistrySettings, Residency, RunError, UnitError,
    VramBudget, VramError,
};

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;
const SECOND: Duration = Duration::from_secs(1);

struct FakeModel;
impl LoadedModel for FakeModel {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// Loads in `load_time` of the manual clock and logs every load and unload.
struct FakeLoader {
    name: &'static str,
    weights_mib: u64,
    workspace_mib_per_item: u64,
    load_time: Duration,
    clock: Arc<ManualClock>,
    log: Arc<Mutex<Vec<String>>>,
}

impl ModelLoader for FakeLoader {
    fn weights_bytes(&self) -> u64 {
        self.weights_mib * MIB
    }
    fn workspace_bytes(&self, class: u32) -> u64 {
        self.workspace_mib_per_item * u64::from(class) * MIB
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.clock.advance(self.load_time);
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(format!("load {}", self.name));
        Ok(Arc::new(FakeModel))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(format!("unload {}", self.name));
    }
}

/// A 10 000 MiB budget, a 120 s minimum residency, a 30 s load wait.
struct World {
    clock: Arc<ManualClock>,
    log: Arc<Mutex<Vec<String>>>,
    events: Arc<RecordingEvents>,
    gov: Arc<EvictingGovernor>,
    reg: ModelRegistry,
}

impl World {
    fn new(load_order: &[&str]) -> Result<Self, VramError> {
        let clock = Arc::new(ManualClock::default());
        let events = Arc::new(RecordingEvents::default());
        let budget = VramBudget {
            vram_budget_mb: 10_000,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let gov = Arc::new(
            EvictingGovernor::new(budget, Arc::new(FakeProbe::new(64 * GIB, 64 * GIB)))?
                .with_events(Arc::clone(&events) as _),
        );
        let settings = RegistrySettings {
            min_residency: 120 * SECOND,
            load_wait: 30 * SECOND,
            load_order: load_order.iter().map(|m| ModelId::new(m)).collect(),
        };
        let reg = ModelRegistry::new(Arc::clone(&gov), Arc::clone(&clock) as _, settings);
        Ok(Self {
            clock,
            log: Arc::default(),
            events,
            gov,
            reg,
        })
    }

    /// Registers `name` with `weights_mib` of weights, 100 MiB of workspace per item.
    fn model(&self, name: &'static str, residency: Residency, weights_mib: u64, load_s: u64) {
        self.model_as(name, Class::Bulk, residency, (weights_mib, load_s));
    }

    /// As [`World::model`], serving `class`.
    fn model_as(
        &self,
        name: &'static str,
        class: Class,
        residency: Residency,
        (weights_mib, load_s): (u64, u64),
    ) {
        let loader = FakeLoader {
            name,
            weights_mib,
            workspace_mib_per_item: 100,
            load_time: Duration::from_secs(load_s),
            clock: Arc::clone(&self.clock),
            log: Arc::clone(&self.log),
        };
        self.reg
            .register_as(
                ModelSpec {
                    id: ModelId::new(name),
                    residency,
                    loader: Arc::new(loader),
                },
                class,
            )
            .unwrap_or_else(|e| unreachable!("{e}"));
    }

    fn load(&self, name: &str) -> Result<(), RegistryError> {
        self.reg
            .acquire(&ModelId::new(name), self.clock.now())
            .map(drop)
    }

    fn state(&self, name: &str) -> Option<ModelState> {
        self.reg.state(&ModelId::new(name))
    }

    fn log(&self) -> Vec<String> {
        self.log.lock().map(|l| l.clone()).unwrap_or_default()
    }
}

#[test]
fn evict_never_targets_model_with_work_in_flight() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 4_000, 1);
    w.model("b", Residency::Lazy, 4_000, 1);
    w.model("c", Residency::Lazy, 4_000, 1);
    w.load("a").unwrap();
    w.load("b").unwrap();
    // "a" is the least recently used, but a queued item of it waits in a batcher.
    let queued = w.reg.work(&ModelId::new("a")).unwrap();
    w.clock.advance(300 * SECOND);
    w.load("c").unwrap();
    assert_eq!(w.state("a"), Some(ModelState::Ready));
    assert_eq!(w.state("b"), Some(ModelState::Absent));
    assert_eq!(w.state("c"), Some(ModelState::Ready));
    // With "a" the only other model and still busy, "b" has to wait.
    match w.load("b") {
        Err(RegistryError::Wait { .. }) => {}
        other => panic!("expected Wait, got {other:?}"),
    }
    drop(queued);
}

#[test]
fn eviction_takes_workspaces_before_weights() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 4_000, 1);
    w.model("b", Residency::Lazy, 4_000, 1);
    let handle = w.reg.acquire(&ModelId::new("a"), w.clock.now()).unwrap();
    // A 30-item unit caches a 3 000 MiB workspace on "a".
    let ran: Result<(), RunError<String>> = w.reg.run_unit(&handle, 30, |_, ws| {
        assert_eq!(ws.bytes(), 3_000 * MIB);
        Ok(())
    });
    ran.unwrap();
    drop(handle);
    w.clock.advance(300 * SECOND);
    // 7 000 of 10 000 MiB leased; "b" needs 4 000: giving back the idle workspace is enough.
    w.load("b").unwrap();
    assert_eq!(w.state("a"), Some(ModelState::Ready));
    assert_eq!(w.gov.available_bytes(), 2_000 * MIB);
    assert!(!w.log().contains(&"unload a".to_owned()));
}

#[test]
fn pinned_model_is_never_evicted() {
    let w = World::new(&[]).unwrap();
    w.model("p", Residency::Pinned, 5_000, 1);
    w.model("l", Residency::Lazy, 2_000, 1);
    w.model("c", Residency::Lazy, 5_000, 1);
    w.reg.load_pinned().unwrap();
    w.clock.advance(3_600 * SECOND);
    // "l" is recent, so inside its minimum residency; "p" has been idle for an hour, and the
    // governor's books say eviction could help (the lazy weights), but "p" is pinned.
    w.load("l").unwrap();
    let since = w.clock.now();
    assert!(matches!(
        w.reg.acquire(&ModelId::new("c"), since),
        Err(RegistryError::Wait { .. })
    ));
    assert_eq!(w.state("p"), Some(ModelState::Ready));
    assert_eq!(w.state("l"), Some(ModelState::Ready));
    assert!(!w.log().contains(&"unload p".to_owned()));
}

#[test]
fn lazy_model_respects_min_residency() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 1);
    w.model("c", Residency::Lazy, 6_000, 1);
    w.load("a").unwrap();
    w.clock.advance(60 * SECOND);
    match w.load("c") {
        // "a" was last used 60 s ago: 60 more to go.
        Err(RegistryError::Wait { retry_after, .. }) => assert_eq!(retry_after, 60 * SECOND),
        other => panic!("expected Wait, got {other:?}"),
    }
    assert_eq!(w.state("a"), Some(ModelState::Ready));
    w.clock.advance(61 * SECOND);
    w.load("c").unwrap();
    assert_eq!(w.state("a"), Some(ModelState::Absent));
    // The evicted model is unloaded before the new one loads, so the two never overlap.
    assert_eq!(w.log(), ["load a", "unload a", "load c"].map(String::from));
}

#[test]
fn switch_waits_for_idle_or_twice_load_time() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 1);
    w.model("c", Residency::Lazy, 6_000, 10);
    // Measure c's load time (10 s), then let a replace it.
    w.load("c").unwrap();
    w.clock.advance(200 * SECOND);
    w.load("a").unwrap();
    assert_eq!(w.state("c"), Some(ModelState::Absent));

    // a was used just now: c waits while its wait is at most twice its 10 s load.
    let since = w.clock.now();
    w.clock.advance(15 * SECOND);
    match w.reg.acquire(&ModelId::new("c"), since) {
        Err(RegistryError::Wait { retry_after, .. }) => assert_eq!(retry_after, 5 * SECOND),
        other => panic!("expected Wait, got {other:?}"),
    }
    // Work in flight on a holds even then.
    let busy = w.reg.work(&ModelId::new("a")).unwrap();
    w.clock.advance(6 * SECOND);
    assert!(matches!(
        w.reg.acquire(&ModelId::new("c"), since),
        Err(RegistryError::Wait { .. })
    ));
    drop(busy);
    w.reg.acquire(&ModelId::new("c"), since).map(drop).unwrap();
    assert_eq!(w.state("a"), Some(ModelState::Absent));
}

#[test]
fn oom_shrinks_class_evicts_and_retries_once() {
    let w = World::new(&[]).unwrap();
    w.model("m", Residency::Pinned, 4_000, 1);
    w.model("idle", Residency::Lazy, 4_000, 1);
    w.reg.load_pinned().unwrap();
    w.load("idle").unwrap();
    w.clock.advance(300 * SECOND);
    let handle = w.reg.acquire(&ModelId::new("m"), w.clock.now()).unwrap();
    let mut calls = 0;
    let out: Result<u32, RunError<String>> = w.reg.run_unit(&handle, 16, |_, _| {
        calls += 1;
        if calls == 1 {
            Err(UnitError::OutOfMemory)
        } else {
            Ok(7)
        }
    });
    assert_eq!(out.unwrap(), 7);
    assert_eq!(calls, 2);
    assert_eq!(w.gov.class_cap(&ModelId::new("m")).get(), 8);
    assert_eq!(w.state("idle"), Some(ModelState::Absent));
    assert_eq!(w.state("m"), Some(ModelState::Ready));
}

#[test]
fn second_oom_fails_only_that_unit() {
    let w = World::new(&[]).unwrap();
    w.model("m", Residency::Pinned, 4_000, 1);
    w.model("other", Residency::Pinned, 1_000, 1);
    w.reg.load_pinned().unwrap();
    let handle = w.reg.acquire(&ModelId::new("m"), w.clock.now()).unwrap();
    let mut calls = 0;
    let out: Result<(), RunError<String>> = w.reg.run_unit(&handle, 8, |_, _| {
        calls += 1;
        Err(UnitError::OutOfMemory)
    });
    assert_eq!(calls, 2, "retried exactly once");
    match out {
        Err(RunError::Registry(e @ RegistryError::UnitOutOfMemory { class: 8, .. })) => {
            assert!(matches!(EngineError::from(e), EngineError::Unavailable(_)));
        }
        other => panic!("expected UnitOutOfMemory, got {other:?}"),
    }
    // Nothing else moved: both models stay, and the next unit runs.
    assert_eq!(w.state("m"), Some(ModelState::Ready));
    assert_eq!(w.state("other"), Some(ModelState::Ready));
    let next: Result<(), RunError<String>> = w.reg.run_unit(&handle, 2, |_, _| Ok(()));
    next.unwrap();
}

#[test]
fn parakeet_loads_last_when_profile_says_so() {
    let w = World::new(&[
        "speakrs-community1",
        "whisper-large-v3-turbo",
        "parakeet-tdt-0_6b-v3",
    ])
    .unwrap();
    // Registered in the "wrong" order on purpose.
    w.model("parakeet-tdt-0_6b-v3", Residency::Pinned, 1_400, 1);
    w.model("speakrs-community1", Residency::Pinned, 100, 1);
    w.model("whisper-large-v3-turbo", Residency::Pinned, 1_700, 1);
    w.reg.load_pinned().unwrap();
    assert_eq!(
        w.log(),
        [
            "load speakrs-community1",
            "load whisper-large-v3-turbo",
            "load parakeet-tdt-0_6b-v3"
        ]
        .map(String::from)
    );
    let loaded = w
        .events
        .events()
        .into_iter()
        .filter(|e| matches!(e, ModelEvent::Loaded(_, true)))
        .count();
    assert_eq!(loaded, 3);

    // A lazy model listed before a loaded, pinned later model can never load.
    let w = World::new(&["whisper-large-v3", "parakeet-tdt-0_6b-v3"]).unwrap();
    w.model("parakeet-tdt-0_6b-v3", Residency::Pinned, 1_400, 1);
    w.model("whisper-large-v3", Residency::Lazy, 3_100, 1);
    w.reg.load_pinned().unwrap();
    match w.load("whisper-large-v3") {
        Err(e @ RegistryError::LoadOrder { .. }) => {
            assert!(matches!(
                EngineError::from(e),
                EngineError::FailedPrecondition(_)
            ));
        }
        other => panic!("expected LoadOrder, got {other:?}"),
    }
}

#[test]
fn load_wait_timeout_is_resource_exhausted_with_retry_hint() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 1);
    w.model("c", Residency::Lazy, 6_000, 1);
    w.load("a").unwrap();
    let since = w.clock.now();
    w.clock.advance(29 * SECOND);
    assert!(matches!(
        w.reg.acquire(&ModelId::new("c"), since),
        Err(RegistryError::Wait { .. })
    ));
    w.clock.advance(SECOND);
    match w.reg.acquire(&ModelId::new("c"), since) {
        Err(e @ RegistryError::ResourceExhausted { .. }) => {
            match EngineError::from(e) {
                // "a" leaves its minimum residency 90 s from now.
                EngineError::ResourceExhausted {
                    reason: RejectReason::DeviceBytes,
                    retry_after,
                } => assert_eq!(retry_after, 90 * SECOND),
                other => panic!("expected ResourceExhausted, got {other:?}"),
            }
        }
        other => panic!("expected ResourceExhausted, got {other:?}"),
    }
}

#[test]
fn eviction_takes_the_lowest_class_first_then_the_least_recently_used() {
    let w = World::new(&[]).unwrap();
    // Plan section 6: a backfill model (toxicity) goes before a bulk one, an interactive one
    // (the search embedder) last, whatever their recency.
    w.model_as("embed", Class::Interactive, Residency::Lazy, (3_000, 1));
    w.model_as("bulk-old", Class::Bulk, Residency::Lazy, (3_000, 1));
    w.model_as("toxic", Class::Backfill, Residency::Lazy, (3_000, 1));
    w.model_as("new", Class::Interactive, Residency::Lazy, (5_000, 1));
    w.load("bulk-old").unwrap();
    w.clock.advance(SECOND);
    w.load("embed").unwrap();
    w.clock.advance(SECOND);
    w.load("toxic").unwrap();
    w.clock.advance(300 * SECOND);
    // 9 000 of 10 000 MiB leased; "new" needs 5 000: two models must go, backfill then bulk.
    w.load("new").unwrap();
    assert_eq!(w.state("embed"), Some(ModelState::Ready));
    assert_eq!(w.state("toxic"), Some(ModelState::Absent));
    assert_eq!(w.state("bulk-old"), Some(ModelState::Absent));
    let unloads: Vec<String> = w
        .log()
        .into_iter()
        .filter(|l| l.starts_with("unload"))
        .collect();
    assert_eq!(
        unloads,
        ["unload toxic", "unload bulk-old"].map(String::from)
    );
}

#[test]
fn idle_eviction_unloads_only_idle_lazy_models_past_the_limit() {
    let w = World::new(&[]).unwrap();
    w.model("pinned", Residency::Pinned, 1_000, 1);
    w.model("busy", Residency::Lazy, 1_000, 1);
    w.model("idle", Residency::Lazy, 1_000, 1);
    w.model("recent", Residency::Lazy, 1_000, 1);
    w.reg.load_pinned().unwrap();
    w.load("idle").unwrap();
    w.load("busy").unwrap();
    let queued = w.reg.work(&ModelId::new("busy")).unwrap();
    w.clock.advance(500 * SECOND);
    w.load("recent").unwrap();
    w.clock.advance(100 * SECOND);
    // "idle" unused for 600 s; "recent" for 100 s (inside the 120 s minimum residency too).
    assert_eq!(w.reg.evict_idle(300 * SECOND), [ModelId::new("idle")]);
    assert_eq!(w.state("idle"), Some(ModelState::Absent));
    assert_eq!(w.state("busy"), Some(ModelState::Ready));
    assert_eq!(w.state("recent"), Some(ModelState::Ready));
    assert_eq!(w.state("pinned"), Some(ModelState::Ready));
    // Its last item done, "busy" counts as used now.
    drop(queued);
    w.clock.advance(60 * SECOND);
    assert_eq!(w.reg.evict_idle(150 * SECOND), [ModelId::new("recent")]);
    // An idle limit below the minimum residency (120 s) is raised to it: "busy" (60 s) stays.
    assert!(w.reg.evict_idle(SECOND).is_empty());
    w.clock.advance(61 * SECOND);
    assert_eq!(w.reg.evict_idle(SECOND), [ModelId::new("busy")]);
    assert_eq!(w.state("pinned"), Some(ModelState::Ready));
}

#[test]
fn a_waiting_acquire_asks_again_until_the_model_is_ready() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 1);
    w.model("c", Residency::Lazy, 6_000, 1);
    w.load("a").unwrap();
    w.clock.advance(300 * SECOND);
    // "a" is past its minimum residency but busy: "c" waits until the item has finished and
    // "a" is idle for its minimum residency again (a finished item marks it used).
    let busy = w.reg.work(&ModelId::new("a")).unwrap();
    let since = w.reg.now();
    assert_eq!(since, w.clock.now(), "the registry's clock");
    let clock = Arc::clone(&w.clock);
    let handle = std::thread::scope(|s| {
        s.spawn(move || {
            std::thread::sleep(Duration::from_millis(50));
            drop(busy);
            clock.advance(121 * SECOND);
        });
        w.reg
            .acquire_waiting(&ModelId::new("c"), since, Duration::from_millis(5))
    })
    .unwrap();
    assert_eq!(handle.id(), &ModelId::new("c"));
    assert_eq!(w.state("a"), Some(ModelState::Absent));
    assert_eq!(w.state("c"), Some(ModelState::Ready));
}

#[test]
fn a_waiting_acquire_ends_at_the_load_wait() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 1);
    w.model("c", Residency::Lazy, 6_000, 1);
    w.load("a").unwrap();
    let since = w.clock.now();
    w.clock.advance(30 * SECOND);
    // "a" is inside its minimum residency and the request has waited admission.load_wait_s.
    let answer = w
        .reg
        .acquire_waiting(&ModelId::new("c"), since, Duration::from_millis(5));
    assert!(
        matches!(answer, Err(RegistryError::ResourceExhausted { .. })),
        "{answer:?}"
    );
    assert_eq!(w.state("a"), Some(ModelState::Ready));
}
