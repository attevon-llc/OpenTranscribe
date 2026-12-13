//! The live-open cap: admission, refusal reasons, the gate it drives and the batch cap
//! it implies; and the live control loop that shrinks that cap when live latency slips.
//! Every test is deterministic: the loop's rule is driven window by
//! window, and its timer runs on tokio's paused clock.

use std::sync::Arc;
use std::sync::{Mutex, mpsc};
use std::time::{Duration, Instant};

use ot_engine_core::{AudioSeconds, Class, FairnessKey};
use ot_engine_gpu::batcher::{Batch, BatcherConfig, BatcherCore, LiveShare, Poll, Submission};
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::runner::{Gate, ModelRunner};
use ot_engine_gpu::sched::{
    Adjust, Aimd, AimdConfig, AimdConfigError, ControlSink, LiveOpenCap, LiveOpenCapConfig,
    LiveRefusal, Signal, drive_control, drive_gates,
};
use ot_engine_gpu::{
    ClassCap, EvictingGovernor, Governor, ModelId, Residency, SystemClock, VramBudget,
};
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
            yield_wait: Duration::ZERO,
        },
        g,
        None,
    )
}

#[tokio::test]
async fn a_session_past_the_slot_count_is_refused_with_a_reason() {
    let gov = floor_governor();
    let cap = cap(2, 15, &gov);
    let _a = cap.admit().await.unwrap();
    let _b = cap.admit().await.unwrap();
    let err = cap.admit().await.unwrap_err();
    assert!(matches!(err, LiveRefusal::AtCapacity { open: 2, max: 2 }));
    assert_eq!(err.code(), "live_at_capacity");
    assert!(err.to_string().contains("2 of 2"));
    assert_eq!(cap.open(), 2);
}

#[tokio::test]
async fn a_dropped_permit_frees_its_slot_and_its_lease() {
    let gov = floor_governor();
    let cap = cap(1, 15, &gov);
    let p = cap.admit().await.unwrap();
    assert_eq!(gov.snapshot().leased_workspace_bytes, 15 * MIB);
    drop(p);
    assert_eq!(cap.open(), 0);
    assert_eq!(gov.snapshot().leased_workspace_bytes, 0);
    assert!(cap.admit().await.is_ok());
}

#[tokio::test]
async fn the_governor_refuses_a_session_the_card_cannot_hold_and_no_slot_leaks() {
    let gov = floor_governor();
    // Models take all but 20 MiB of the 7000 MiB usable on the floor card.
    let _weights = gov
        .lease_weights(&ModelId::new("asr"), 6_980 * MIB, Residency::Pinned)
        .unwrap();
    let cap = cap(8, 15, &gov);
    let _one = cap.admit().await.unwrap();
    let err = cap.admit().await.unwrap_err();
    assert!(matches!(err, LiveRefusal::NoVram { .. }));
    assert_eq!(err.code(), "live_no_vram");
    assert_eq!(cap.open(), 1, "the refused session must not hold a slot");
}

#[tokio::test]
async fn zero_slots_admit_nothing() {
    let gov = floor_governor();
    assert!(matches!(
        cap(0, 15, &gov).admit().await,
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
    let a = cap.admit().await.unwrap();
    let b = cap.admit().await.unwrap();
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
        let rt = tokio::runtime::Builder::new_current_thread().build().unwrap();
        let gate = Gate::default();
        let mut b = batcher();
        let now = Instant::now();
        let mut permits = Vec::new();
        let mut next = 0u32;
        for s in steps {
            match s {
                Step::Open => { if let Ok(p) = rt.block_on(cap.admit()) { permits.push(p); } }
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

// ---- The live control loop ----

fn signal(name: &str, budget_ms: u64) -> Signal {
    Signal {
        name: name.to_owned(),
        budget: Duration::from_millis(budget_ms),
    }
}

fn aimd_cfg(steps: u32, recover_windows: u32) -> AimdConfig {
    AimdConfig {
        window: Duration::from_secs(2),
        steps,
        recover_windows,
        min_samples: 10,
        signals: vec![signal("live", 150)],
    }
}

/// `n` samples of `latency_ms` on the latency `name`.
fn feed(aimd: &Arc<Aimd>, name: &str, n: usize, latency_ms: u64) {
    let Some(rec) = aimd.recorder(name) else {
        unreachable!("{name} is not watched")
    };
    for _ in 0..n {
        rec.record(Duration::from_millis(latency_ms));
    }
}

#[test]
fn settings_the_loop_cannot_run_with_are_refused() {
    let with = |f: fn(&mut AimdConfig)| {
        let mut c = aimd_cfg(16, 1);
        f(&mut c);
        Aimd::new(c).unwrap_err()
    };
    assert_eq!(with(|c| c.steps = 0), AimdConfigError::Zero("steps"));
    assert_eq!(
        with(|c| c.window = Duration::ZERO),
        AimdConfigError::Zero("window")
    );
    assert_eq!(
        with(|c| c.recover_windows = 0),
        AimdConfigError::Zero("recover_windows")
    );
    assert_eq!(
        with(|c| c.min_samples = 0),
        AimdConfigError::Zero("min_samples")
    );
    assert_eq!(
        with(|c| c.signals[0].budget = Duration::ZERO),
        AimdConfigError::Zero("a latency budget")
    );
    assert_eq!(with(|c| c.signals.clear()), AimdConfigError::NoSignals);
    assert_eq!(
        with(|c| c.signals.push(signal("live", 200))),
        AimdConfigError::Duplicate("live".to_owned())
    );
    assert!(Aimd::new(AimdConfig::default()).is_ok());
}

#[test]
fn a_window_over_budget_halves_the_share_and_never_below_one_step() {
    let aimd = Aimd::new(aimd_cfg(16, 1)).unwrap();
    assert_eq!(aimd.share(), LiveShare::FULL);
    let mut levels = Vec::new();
    for _ in 0..6 {
        feed(&aimd, "live", 10, 400);
        aimd.judge();
        levels.push(aimd.level());
    }
    assert_eq!(
        levels,
        [8, 4, 2, 1, 1, 1],
        "halved within one window each time"
    );
    assert!(aimd.share().of(8) >= 1);
    assert_eq!(
        aimd.counts().shrinks,
        4,
        "a breach at the floor changes nothing"
    );
}

#[test]
fn healthy_windows_grow_one_step_at_a_time_and_never_past_the_live_open_cap() {
    let aimd = Aimd::new(aimd_cfg(4, 2)).unwrap();
    feed(&aimd, "live", 10, 400);
    assert_eq!(aimd.judge(), Some(Adjust::Shrink { from: 4, to: 2 }));
    let mut seen = Vec::new();
    for _ in 0..10 {
        feed(&aimd, "live", 10, 20);
        seen.push(aimd.judge());
    }
    assert_eq!(
        seen[..4],
        [
            None,
            Some(Adjust::Grow { from: 2, to: 3 }),
            None,
            Some(Adjust::Grow { from: 3, to: 4 }),
        ],
        "one step after every two healthy windows"
    );
    assert!(seen[4..].iter().all(Option::is_none), "{seen:?}");
    assert_eq!(aimd.level(), 4);
    assert_eq!(aimd.share(), LiveShare::FULL);
}

#[test]
fn a_window_with_too_few_samples_judges_nothing_and_carries_them_over() {
    let aimd = Aimd::new(aimd_cfg(16, 1)).unwrap();
    feed(&aimd, "live", 6, 400);
    assert_eq!(aimd.judge(), None);
    feed(&aimd, "live", 6, 400);
    assert_eq!(aimd.judge(), Some(Adjust::Shrink { from: 16, to: 8 }));
}

#[test]
fn latency_measured_before_a_change_never_judges_the_window_after_it() {
    let aimd = Aimd::new(aimd_cfg(16, 1)).unwrap();
    feed(&aimd, "live", 50, 400);
    assert_eq!(aimd.judge(), Some(Adjust::Shrink { from: 16, to: 8 }));
    assert_eq!(
        aimd.judge(),
        None,
        "the old samples were cleared with the change"
    );
    assert_eq!(aimd.level(), 8);
}

#[test]
fn the_p95_decides_not_the_worst_sample() {
    let aimd = Aimd::new(aimd_cfg(16, 1)).unwrap();
    feed(&aimd, "live", 2, 900);
    feed(&aimd, "live", 98, 100);
    assert_eq!(
        aimd.judge(),
        None,
        "two slow ticks in a hundred are inside p95"
    );
    feed(&aimd, "live", 10, 900);
    feed(&aimd, "live", 90, 100);
    assert_eq!(aimd.judge(), Some(Adjust::Shrink { from: 16, to: 8 }));
}

#[test]
fn any_watched_latency_over_its_own_budget_shrinks_the_share() {
    let mut cfg = aimd_cfg(16, 1);
    cfg.signals = vec![signal("streaming", 150), signal("redecode", 1_200)];
    let aimd = Aimd::new(cfg).unwrap();
    assert!(aimd.recorder("unknown").is_none());
    feed(&aimd, "streaming", 10, 100);
    feed(&aimd, "redecode", 10, 1_000);
    assert_eq!(aimd.judge(), None, "both under their own budgets");
    feed(&aimd, "streaming", 10, 100);
    feed(&aimd, "redecode", 10, 1_500);
    assert_eq!(aimd.judge(), Some(Adjust::Shrink { from: 16, to: 8 }));
}

#[test]
fn an_idle_card_drops_its_samples_and_keeps_its_level() {
    let aimd = Aimd::new(aimd_cfg(16, 1)).unwrap();
    feed(&aimd, "live", 10, 400);
    aimd.judge();
    feed(&aimd, "live", 10, 400);
    aimd.idle();
    assert_eq!(
        aimd.judge(),
        None,
        "samples of ended sessions judge nothing"
    );
    assert_eq!(aimd.level(), 8);
}

#[test]
fn a_share_scales_the_live_open_cap_and_never_lifts_it() {
    // live_open_max_batch 2, max_batch 8.
    let b = batcher();
    assert_eq!(
        b.cap_at(false, LiveShare::of_steps(1, 16)),
        8,
        "a closed gate ignores the share"
    );
    assert_eq!(b.cap_at(true, LiveShare::FULL), 2);
    assert_eq!(b.cap_at(true, LiveShare::of_steps(8, 16)), 1);
    assert_eq!(
        b.cap_at(true, LiveShare::of_steps(1, 16)),
        1,
        "never below one item"
    );
    assert_eq!(LiveShare::of_steps(9, 16).of(8), 5, "rounded up");
    assert_eq!(
        LiveShare::of_steps(40, 16),
        LiveShare::FULL,
        "never above the whole cap"
    );
}

/// A card where live p95 grows with the batch beside it: 40 ms plus 20 ms per batch item, so a
/// batch of 5 holds the 150 ms budget and 6 does not.
fn simulated_p95_ms(batch: u32) -> u64 {
    40 + 20 * u64::from(batch)
}

#[test]
fn on_a_simulated_card_the_loop_finds_the_largest_batch_that_holds_the_budget() {
    let aimd = Aimd::new(aimd_cfg(16, 1)).unwrap();
    let live_open_max_batch = 8;
    let mut over = 0;
    let mut batches = Vec::new();
    for _ in 0..200 {
        let batch = aimd.share().of(live_open_max_batch);
        batches.push(batch);
        let p95 = simulated_p95_ms(batch);
        if p95 > 150 {
            over += 1;
        }
        feed(&aimd, "live", 20, p95);
        aimd.judge();
    }
    assert_eq!(batches[0], 8, "starts at the static cap");
    assert!(batches.iter().all(|&b| (1..=8).contains(&b)));
    let settled = &batches[20..];
    assert!(
        settled.iter().filter(|&&b| b > 5).count() * 4 <= settled.len(),
        "over budget in at most a quarter of windows: {settled:?}"
    );
    assert!(
        settled.contains(&5),
        "it probes back up to the largest batch that holds: {settled:?}"
    );
    assert!(over < 200 / 4, "{over} windows over budget");
}

#[derive(Debug, Clone, Copy)]
enum Window {
    Over,
    Under,
    Sparse,
}

fn windows() -> impl Strategy<Value = Vec<Window>> {
    prop::collection::vec(
        prop_oneof![
            Just(Window::Over),
            Just(Window::Under),
            Just(Window::Sparse)
        ],
        1..120,
    )
}

proptest! {
    /// Whatever the latency does, the level stays in 1..=steps, a shrink is an exact halving
    /// (floor 1), and a grow is one step after exactly `recover_windows` healthy windows.
    #[test]
    fn the_rule_holds_its_floor_its_ceiling_and_its_steps(
        ws in windows(), steps in 1u32..40, recover in 1u32..4,
    ) {
        let aimd = Aimd::new(aimd_cfg(steps, recover)).unwrap();
        let mut healthy = 0;
        for w in ws {
            let before = aimd.level();
            match w {
                Window::Over => feed(&aimd, "live", 10, 400),
                Window::Under => feed(&aimd, "live", 10, 20),
                Window::Sparse => {}
            }
            let got = aimd.judge();
            let after = aimd.level();
            prop_assert!((1..=steps).contains(&after), "level {after} of {steps}");
            match w {
                Window::Over => {
                    healthy = 0;
                    prop_assert_eq!(after, (before / 2).max(1));
                }
                Window::Under if before < steps => {
                    healthy += 1;
                    if healthy == recover {
                        healthy = 0;
                        prop_assert_eq!(got, Some(Adjust::Grow { from: before, to: before + 1 }));
                    } else {
                        prop_assert_eq!(got, None);
                    }
                }
                Window::Under => {
                    healthy = 0;
                    prop_assert_eq!(got, None);
                }
                Window::Sparse => prop_assert_eq!(got, None),
            }
        }
    }
}

#[test]
fn a_dispatched_batch_is_not_touched_and_the_next_is_formed_at_the_new_share() {
    let mut core = BatcherCore::new(
        BatcherConfig {
            preferred_batch_sizes: vec![],
            max_batch: 8,
            max_queue_delay: Duration::ZERO,
            max_queue_size: 512,
            live_open_max_batch: 8,
            backfill_min_share: 0.0,
        },
        ClassCap::default(),
    );
    let now = Instant::now();
    for i in 0..16 {
        let sub = Submission {
            class: Class::Bulk,
            fairness: FairnessKey([1; 16]),
            cost: AudioSeconds(1.0),
            key: (),
            item: i,
        };
        assert!(core.submit(sub, now).is_ok());
    }
    let gate = Arc::new(Gate::default());
    gate.set_live_open(true);
    let (started_tx, started) = mpsc::sync_channel::<usize>(8);
    let (release_tx, release) = mpsc::sync_channel::<()>(8);
    let runner = ModelRunner::spawn(
        ModelId::new("whisper"),
        core,
        Arc::clone(&gate),
        Arc::new(SystemClock),
        move |b: Batch<u32, ()>| {
            let _ = started_tx.send(b.items.len());
            let _ = release.recv_timeout(Duration::from_secs(5));
        },
    )
    .unwrap();
    let wait = Duration::from_secs(5);
    assert_eq!(
        started.recv_timeout(wait).unwrap(),
        8,
        "dispatched at the whole cap"
    );
    gate.set_live_share(LiveShare::of_steps(1, 2));
    release_tx.send(()).unwrap();
    assert_eq!(
        started.recv_timeout(wait).unwrap(),
        4,
        "formed at the new share"
    );
    release_tx.send(()).unwrap();
    assert_eq!(started.recv_timeout(wait).unwrap(), 4);
    release_tx.send(()).unwrap();
    runner.shutdown(wait).unwrap();
}

/// What a control loop reported.
#[derive(Debug, Default)]
struct Reported {
    shares: Mutex<Vec<LiveShare>>,
    adjusts: Mutex<Vec<Adjust>>,
}

impl ControlSink for Reported {
    fn share(&self, share: LiveShare) {
        self.shares
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .push(share);
    }
    fn adjusted(&self, adjust: Adjust) {
        self.adjusts
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .push(adjust);
    }
}

fn no_sink() -> Arc<dyn ControlSink> {
    Arc::new(Reported::default())
}

/// A cap with no session open, a loop rule, and a gate for it.
fn control_rig(cfg: AimdConfig) -> (Arc<LiveOpenCap>, Arc<Aimd>, Arc<Gate>) {
    let cap = cap(4, 15, &floor_governor());
    let aimd = Aimd::new(cfg).unwrap_or_else(|e| unreachable!("{e}"));
    (cap, aimd, Arc::new(Gate::default()))
}

#[tokio::test(start_paused = true)]
async fn the_loop_sets_every_gate_each_window_and_restores_them_when_the_cap_is_dropped() {
    let (cap, aimd, gate) = control_rig(aimd_cfg(16, 1));
    let other = Arc::new(Gate::default());
    let sink = Arc::new(Reported::default());
    let task = tokio::spawn(drive_control(
        Arc::clone(&aimd),
        cap.subscribe(),
        vec![Arc::clone(&gate), Arc::clone(&other)],
        Arc::clone(&sink) as Arc<dyn ControlSink>,
    ));
    let permit = cap.admit().await.unwrap();
    tokio::task::yield_now().await;
    feed(&aimd, "live", 10, 400);
    tokio::time::advance(aimd.window()).await;
    tokio::task::yield_now().await;
    assert_eq!(gate.live_share(), LiveShare::of_steps(8, 16));
    assert_eq!(other.live_share(), LiveShare::of_steps(8, 16));
    drop(permit);
    drop(cap);
    task.await.unwrap();
    assert_eq!(gate.live_share(), LiveShare::FULL, "no loop, no shrink");
    assert_eq!(other.live_share(), LiveShare::FULL);
    let half = LiveShare::of_steps(8, 16);
    assert_eq!(
        *sink.shares.lock().unwrap(),
        [LiveShare::FULL, half, LiveShare::FULL],
        "the sink sees the share at the start, after the change and at the end"
    );
    assert_eq!(
        *sink.adjusts.lock().unwrap(),
        [Adjust::Shrink { from: 16, to: 8 }]
    );
}

#[tokio::test(start_paused = true)]
async fn the_loop_judges_nothing_while_no_session_is_open() {
    let (cap, aimd, gate) = control_rig(aimd_cfg(16, 1));
    let task = tokio::spawn(drive_control(
        Arc::clone(&aimd),
        cap.subscribe(),
        vec![Arc::clone(&gate)],
        no_sink(),
    ));
    feed(&aimd, "live", 10, 400);
    for _ in 0..5 {
        tokio::time::advance(aimd.window()).await;
        tokio::task::yield_now().await;
    }
    assert_eq!(aimd.counts().windows, 0);
    assert_eq!(gate.live_share(), LiveShare::FULL);
    drop(cap);
    task.await.unwrap();
}

#[tokio::test(start_paused = true)]
async fn a_stalled_loop_does_not_judge_the_missed_windows_at_once() {
    let (cap, aimd, gate) = control_rig(aimd_cfg(16, 1));
    let _permit = cap.admit().await.unwrap();
    let task = tokio::spawn(drive_control(
        Arc::clone(&aimd),
        cap.subscribe(),
        vec![Arc::clone(&gate)],
        no_sink(),
    ));
    tokio::task::yield_now().await;
    let first = aimd.counts().windows;
    // Ten windows pass while the loop cannot run.
    tokio::time::advance(aimd.window() * 10).await;
    for _ in 0..20 {
        tokio::task::yield_now().await;
    }
    let after = aimd.counts().windows;
    assert!(
        after - first <= 1,
        "{} windows judged at once",
        after - first
    );
    task.abort();
}
