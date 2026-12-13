//! Live admission under batch pressure: the live reserve holds whatever batch work leases, and a
//! session beyond it makes batch work give way in order (evict idle models, halve the running
//! models' batch caps, wait a bounded time for a unit to finish) before it is refused, with what
//! was tried. Wave Dec-13 (RTX 3080 Ti, about 20 batch files queued): two sessions were refused
//! asking 15,728,640 B while 10,661,080,088 B were leased against a 10,538,975,232 B budget the
//! NVML sampler had shrunk under the leases (`.claude/tmp/wv13/lease/engine-full.log`).

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::sync::{Arc, Mutex, PoisonError, mpsc};
use std::time::Duration;

use common::{GIB, MIB, World};
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::sched::{
    BatchYield, LiveOpenCap, LiveOpenCapConfig, LiveRefusal, YieldStep, Yielded,
};
use ot_engine_gpu::{
    EvictingGovernor, Governor, Lease, ModelId, ModelState, Residency, RunError, VramBudget,
    VramError,
};

const SESSION_MB: u64 = 15;

/// A governor over `usable_mb` (no headroom) on a card with room to spare.
fn governor(usable_mb: u64) -> Arc<EvictingGovernor> {
    let budget = VramBudget {
        vram_budget_mb: usable_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let probe = Arc::new(FakeProbe::new(64 * GIB, 64 * GIB));
    Arc::new(EvictingGovernor::new(budget, probe).unwrap_or_else(|e| unreachable!("{e}")))
}

fn cap(
    max: u32,
    wait: Duration,
    gov: &Arc<EvictingGovernor>,
    batch: Option<Arc<dyn BatchYield>>,
) -> Arc<LiveOpenCap> {
    LiveOpenCap::new(
        LiveOpenCapConfig {
            max_sessions: max,
            session_bytes: SESSION_MB * MIB,
            model: ModelId::new("live-session"),
            yield_wait: wait,
        },
        Arc::clone(gov) as Arc<dyn Governor>,
        batch,
    )
}

/// Batch work that fills every byte a batch lease may take.
fn fill(gov: &EvictingGovernor) -> Lease {
    gov.lease_weights(
        &ModelId::new("batch"),
        gov.available_bytes(),
        Residency::Pinned,
    )
    .unwrap_or_else(|e| unreachable!("{e}"))
}

#[tokio::test]
async fn the_reserve_holds_every_reserved_session_beside_a_full_batch_load() {
    let gov = governor(10_000);
    gov.set_live_reserve(4 * SESSION_MB * MIB);
    let batch = fill(&gov);
    assert_eq!(
        batch.bytes(),
        (10_000 - 60) * MIB,
        "batch leases stop at the reserve"
    );
    match gov.lease_workspace(&ModelId::new("batch"), MIB) {
        Err(VramError::OverBudget { held, .. }) => assert_eq!(held, 60 * MIB),
        other => panic!("a batch lease took the reserve: {other:?}"),
    }
    // The NVML sampler shrinks the budget under the leases, as on the wave's 3080 Ti.
    gov.observe_external(200 * MIB);
    let cap = cap(5, Duration::ZERO, &gov, None);
    let mut held = Vec::new();
    for _ in 0..4 {
        let permit = cap.admit().await.unwrap_or_else(|e| unreachable!("{e}"));
        assert_eq!(
            permit.yielded(),
            &Yielded::default(),
            "nothing had to give way"
        );
        held.push(permit);
    }
    assert_eq!(
        gov.snapshot().live_reserved_bytes,
        0,
        "the reserve is in use"
    );
    let fifth = cap
        .admit()
        .await
        .expect_err("beyond the reserve on a full card");
    assert!(matches!(fifth, LiveRefusal::NoVram { .. }), "{fifth}");
    drop(held);
    assert_eq!(
        gov.snapshot().live_reserved_bytes,
        60 * MIB,
        "back to the reserve"
    );
}

#[test]
fn lowering_the_reserve_gives_it_to_batch_work_and_the_room_counts_it() {
    let gov = governor(1_000);
    gov.set_live_reserve(60 * MIB);
    assert_eq!(gov.available_bytes(), 940 * MIB);
    let room = gov.room(940 * MIB);
    assert_eq!(room.live_reserved_bytes, 60 * MIB);
    assert!(!room.never_fits());
    assert!(
        gov.room(941 * MIB).never_fits(),
        "the reserve is never evictable"
    );
    gov.set_live_reserve(15 * MIB);
    assert_eq!(gov.available_bytes(), 985 * MIB);
}

/// A fake batch side: records the steps in order, and gives a lease back at the step named.
#[derive(Default)]
struct Steps {
    calls: Mutex<Vec<&'static str>>,
    held: Mutex<Option<(&'static str, Lease)>>,
}

impl Steps {
    fn giving_back_at(step: &'static str, lease: Lease) -> Arc<Self> {
        Arc::new(Self {
            calls: Mutex::default(),
            held: Mutex::new(Some((step, lease))),
        })
    }

    fn step(&self, name: &'static str) {
        self.calls
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(name);
        let mut held = self.held.lock().unwrap_or_else(PoisonError::into_inner);
        if held.as_ref().is_some_and(|(at, _)| *at == name) {
            *held = None;
        }
    }

    fn calls(&self) -> Vec<&'static str> {
        self.calls
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }
}

impl BatchYield for Steps {
    fn evict_idle(&self, _bytes: u64) -> Vec<ModelId> {
        self.step("evict");
        vec![ModelId::new("idle")]
    }

    fn shrink_batch(&self) -> Vec<(ModelId, u32)> {
        self.step("shrink");
        vec![(ModelId::new("running"), 4)]
    }
}

#[tokio::test]
async fn batch_work_gives_way_in_order_evict_then_shrink_and_stops_at_the_first_that_makes_room() {
    for (step, by, calls) in [
        ("evict", YieldStep::Evict, vec!["evict"]),
        ("shrink", YieldStep::Shrink, vec!["evict", "shrink"]),
    ] {
        let gov = governor(1_000);
        let steps = Steps::giving_back_at(step, fill(&gov));
        let cap = cap(1, Duration::ZERO, &gov, Some(Arc::clone(&steps) as _));
        let permit = cap.admit().await.unwrap_or_else(|e| unreachable!("{e}"));
        assert_eq!(permit.yielded().by, Some(by));
        assert_eq!(steps.calls(), calls);
    }
}

#[tokio::test(start_paused = true)]
async fn the_last_step_waits_for_a_batch_unit_under_a_claim_no_batch_lease_can_take() {
    let gov = governor(1_000);
    let unit = fill(&gov);
    let steps = Arc::new(Steps::default());
    let cap = cap(
        1,
        Duration::from_secs(2),
        &gov,
        Some(Arc::clone(&steps) as _),
    );
    let admitting = tokio::spawn({
        let cap = Arc::clone(&cap);
        async move { cap.admit().await }
    });
    for _ in 0..100 {
        if gov.live_claimed() > 0 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(1)).await;
    }
    assert!(gov.live_claimed() > 0, "the session waits under a claim");
    assert_eq!(steps.calls(), ["evict", "shrink"]);
    tokio::time::sleep(Duration::from_millis(500)).await;
    // The unit ends; the next batch lease of the same size cannot take the claimed bytes.
    let size = unit.bytes();
    drop(unit);
    assert!(
        gov.lease_workspace(&ModelId::new("batch"), size).is_err(),
        "the claim fences the bytes the unit gave back"
    );
    let permit = admitting
        .await
        .unwrap_or_else(|e| unreachable!("{e}"))
        .unwrap_or_else(|e| unreachable!("{e}"));
    let yielded = permit.yielded();
    assert_eq!(yielded.by, Some(YieldStep::Wait));
    let waited = yielded.waited.unwrap_or_default();
    assert!(waited >= Duration::from_millis(500) && waited < Duration::from_secs(2));
    assert_eq!(gov.live_claimed(), 0, "the claim ends with the wait");
}

#[tokio::test(start_paused = true)]
async fn the_wait_is_bounded_and_the_refusal_says_what_was_tried() {
    let gov = governor(1_000);
    let _unit = fill(&gov);
    let steps = Arc::new(Steps::default());
    let cap = cap(
        1,
        Duration::from_secs(2),
        &gov,
        Some(Arc::clone(&steps) as _),
    );
    let started = tokio::time::Instant::now();
    let refusal = cap.admit().await.expect_err("nothing gave memory back");
    assert_eq!(
        started.elapsed(),
        Duration::from_secs(2),
        "exactly the bound"
    );
    assert_eq!(refusal.code(), "live_no_vram");
    let LiveRefusal::NoVram { yielded, .. } = &refusal else {
        panic!("{refusal:?}");
    };
    assert_eq!(yielded.evicted, [ModelId::new("idle")]);
    assert_eq!(yielded.shrunk, [(ModelId::new("running"), 4)]);
    assert_eq!(yielded.waited, Some(Duration::from_secs(2)));
    assert_eq!(yielded.by, None);
    let text = refusal.to_string();
    for part in [
        "1 idle model unloaded (idle)",
        "running to 4",
        "waited 2000 ms",
    ] {
        assert!(text.contains(part), "{part:?} missing from {text:?}");
    }
    assert_eq!(cap.open(), 0, "the refused session holds no slot");
    assert_eq!(gov.live_claimed(), 0);
}

/// The registry is the card's batch side: an idle lazy model inside its minimum residency gives
/// way to a live session at the first step.
#[tokio::test]
async fn an_idle_model_inside_its_hold_is_evicted_for_a_live_session() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model("speakrs", Residency::Pinned, 9_100, 1);
    w.model("tiny", Residency::Lazy, 900, 60);
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    w.load("tiny").unwrap_or_else(|e| unreachable!("{e}"));
    let cap = cap(
        1,
        Duration::ZERO,
        &w.gov,
        Some(Arc::new(w.reg.clone()) as _),
    );
    let permit = cap.admit().await.unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(permit.yielded().by, Some(YieldStep::Evict));
    assert_eq!(permit.yielded().evicted, [ModelId::new("tiny")]);
    assert_eq!(w.state("tiny"), Some(ModelState::Absent));
    assert_eq!(w.state("speakrs"), Some(ModelState::Ready), "pinned stays");
}

/// A unit running when the session arrives is never stopped: its model is not evicted, its next
/// batch is halved, and the session gets the memory the unit gives back when it ends.
#[tokio::test]
async fn a_running_unit_is_never_killed_its_cap_halves_and_its_memory_goes_to_the_session() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model("speakrs", Residency::Pinned, 9_500, 1);
    w.model("asr", Residency::Lazy, 100, 1);
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    let asr = ModelId::new("asr");
    let handle = w
        .reg
        .acquire(&asr, w.reg.now())
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (started_tx, started_rx) = mpsc::channel();
    let (go_tx, go_rx) = mpsc::channel::<()>();
    let reg = w.reg.clone();
    // A unit of 4 items: 400 MiB of workspace fills the card to the last byte.
    let unit = std::thread::spawn(move || {
        let ran: Result<(), RunError<String>> = reg.run_unit(&handle, 4, |_, ws| {
            assert_eq!(ws.bytes(), 400 * MIB);
            started_tx.send(()).unwrap_or_else(|e| unreachable!("{e}"));
            go_rx
                .recv_timeout(Duration::from_secs(10))
                .map_err(|e| ot_engine_gpu::UnitError::Failed(e.to_string()))
        });
        ran
    });
    started_rx
        .recv_timeout(Duration::from_secs(10))
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.gov.available_bytes(), 0);
    let cap = cap(
        1,
        Duration::from_secs(10),
        &w.gov,
        Some(Arc::new(w.reg.clone()) as _),
    );
    let admitting = tokio::spawn({
        let cap = Arc::clone(&cap);
        async move { cap.admit().await }
    });
    for _ in 0..1_000 {
        if w.gov.live_claimed() > 0 {
            break;
        }
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    assert!(w.gov.live_claimed() > 0, "the session waits under a claim");
    assert_eq!(
        w.state("asr"),
        Some(ModelState::Ready),
        "a model at work is never evicted"
    );
    assert_eq!(w.gov.class_cap(&asr).get(), 2, "its next batch is halved");
    go_tx.send(()).unwrap_or_else(|e| unreachable!("{e}"));
    let ran = unit
        .join()
        .unwrap_or_else(|_| unreachable!("the unit thread"));
    assert!(ran.is_ok(), "the unit ran to its end: {ran:?}");
    let permit = tokio::time::timeout(Duration::from_secs(10), admitting)
        .await
        .unwrap_or_else(|e| unreachable!("{e}"))
        .unwrap_or_else(|e| unreachable!("{e}"))
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(permit.yielded().by, Some(YieldStep::Wait));
    assert_eq!(permit.yielded().evicted, Vec::<ModelId>::new());
    assert_eq!(permit.yielded().shrunk, [(asr, 2)]);
    assert!(!w.log().iter().any(|l| l == "unload asr"), "{:?}", w.log());
    assert_eq!(
        w.gov.snapshot().leased_workspace_bytes,
        SESSION_MB * MIB,
        "the finished unit's workspace went back, not to the cache"
    );
}
