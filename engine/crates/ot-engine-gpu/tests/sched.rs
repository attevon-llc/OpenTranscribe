//! The live-open cap (L4-D1): admission, refusal reasons, the gate it drives and the batch cap
//! it implies (wave-4 plan section 12.5).

use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_core::{AudioSeconds, Class, FairnessKey};
use ot_engine_gpu::batcher::{BatcherConfig, BatcherCore, Poll, Submission};
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::runner::Gate;
use ot_engine_gpu::sched::{LiveOpenCap, LiveOpenCapConfig, LiveRefusal, drive_gates};
use ot_engine_gpu::{ClassCap, EvictingGovernor, Governor, ModelId, Residency, VramBudget};
use proptest::prelude::*;

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;

/// The 8 GB floor profile: 8000 MiB budget, 1000 headroom: 7000 MiB usable.
fn floor_governor() -> Arc<EvictingGovernor> {
    let budget = VramBudget {
        vram_budget_mb: 8_000,
        headroom_mb: 1_000,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let probe = Arc::new(FakeProbe::new(64 * GIB, 64 * GIB));
    Arc::new(EvictingGovernor::new(budget, probe).unwrap_or_else(|e| unreachable!("{e}")))
}

fn cap(max: u32, session_mb: u64, gov: &Arc<EvictingGovernor>) -> Arc<LiveOpenCap> {
    let g: Arc<dyn Governor> = gov.clone();
    LiveOpenCap::new(
        LiveOpenCapConfig {
            max_sessions: max,
            session_bytes: session_mb * MIB,
            model: ModelId::new("live"),
        },
        g,
    )
}

#[test]
fn a_session_past_the_slot_count_is_refused_with_a_reason() {
    let gov = floor_governor();
    let cap = cap(2, 15, &gov);
    let _a = cap.admit().unwrap();
    let _b = cap.admit().unwrap();
    let err = cap.admit().unwrap_err();
    assert!(matches!(err, LiveRefusal::AtCapacity { open: 2, max: 2 }));
    assert_eq!(err.code(), "live_at_capacity");
    assert!(err.to_string().contains("2 of 2"));
    assert_eq!(cap.open(), 2);
}

#[test]
fn a_dropped_permit_frees_its_slot_and_its_lease() {
    let gov = floor_governor();
    let cap = cap(1, 15, &gov);
    let p = cap.admit().unwrap();
    assert_eq!(gov.snapshot().leased_workspace_bytes, 15 * MIB);
    drop(p);
    assert_eq!(cap.open(), 0);
    assert_eq!(gov.snapshot().leased_workspace_bytes, 0);
    assert!(cap.admit().is_ok());
}

#[test]
fn the_governor_refuses_a_session_the_card_cannot_hold_and_no_slot_leaks() {
    let gov = floor_governor();
    // Models take all but 20 MiB of the 7000 MiB usable on the floor card.
    let _weights = gov
        .lease_weights(&ModelId::new("asr"), 6_980 * MIB, Residency::Pinned)
        .unwrap();
    let cap = cap(8, 15, &gov);
    let _one = cap.admit().unwrap();
    let err = cap.admit().unwrap_err();
    assert!(matches!(err, LiveRefusal::NoVram(_)));
    assert_eq!(err.code(), "live_no_vram");
    assert_eq!(cap.open(), 1, "the refused session must not hold a slot");
}

#[test]
fn zero_slots_admit_nothing() {
    let gov = floor_governor();
    assert!(matches!(
        cap(0, 15, &gov).admit(),
        Err(LiveRefusal::AtCapacity { open: 0, max: 0 })
    ));
}

#[tokio::test]
async fn the_gate_is_open_exactly_while_a_session_is() {
    let gov = floor_governor();
    let cap = cap(2, 15, &gov);
    let gate = Arc::new(Gate::default());
    let mut rx = cap.subscribe();
    let task = tokio::spawn(drive_gates(cap.subscribe(), vec![Arc::clone(&gate)]));
    assert!(!gate.live_open());
    let a = cap.admit().unwrap();
    let b = cap.admit().unwrap();
    rx.changed().await.unwrap();
    tokio::task::yield_now().await;
    assert!(gate.live_open());
    drop(a);
    tokio::task::yield_now().await;
    assert!(gate.live_open(), "one session is still open");
    drop(b);
    tokio::task::yield_now().await;
    assert!(
        !gate.live_open(),
        "the cap is lifted when the last session ends"
    );
    drop(cap);
    task.await.unwrap();
}

fn batcher() -> BatcherCore<u32, ()> {
    BatcherCore::new(
        BatcherConfig {
            preferred_batch_sizes: vec![],
            max_batch: 8,
            max_queue_delay: Duration::ZERO,
            max_queue_size: 512,
            live_open_max_batch: 2,
            backfill_min_share: 0.0,
        },
        ClassCap::default(),
    )
}

#[derive(Debug, Clone)]
enum Step {
    Open,
    Close,
    Submit(u8),
    Poll,
}

fn steps() -> impl Strategy<Value = Vec<Step>> {
    prop::collection::vec(
        prop_oneof![
            Just(Step::Open),
            Just(Step::Close),
            (1u8..6).prop_map(Step::Submit),
            Just(Step::Poll),
        ],
        1..80,
    )
}

proptest! {
    /// With a session open no dispatched batch exceeds the cap; with none open the cap is lifted.
    #[test]
    fn no_batch_exceeds_the_cap_while_a_session_is_open(steps in steps()) {
        let gov = floor_governor();
        let cap = cap(3, 15, &gov);
        let gate = Gate::default();
        let mut b = batcher();
        let now = Instant::now();
        let mut permits = Vec::new();
        let mut next = 0u32;
        for s in steps {
            match s {
                Step::Open => { if let Ok(p) = cap.admit() { permits.push(p); } }
                Step::Close => { permits.pop(); }
                Step::Submit(n) => for _ in 0..n {
                    let sub = Submission {
                        class: Class::Bulk,
                        fairness: FairnessKey([1; 16]),
                        cost: AudioSeconds(1.0),
                        key: (),
                        item: next,
                    };
                    next += 1;
                    let _ = b.submit(sub, now);
                },
                Step::Poll => {
                    gate.set_live_open(cap.open() > 0);
                    if let Poll::Ready(batch) = b.poll(now, gate.live_open()) {
                        let n = batch.items.len();
                        if gate.live_open() {
                            prop_assert!(n <= 2, "batch of {n} with a session open");
                        } else {
                            prop_assert!(n <= 8);
                        }
                    }
                }
            }
        }
    }
}
