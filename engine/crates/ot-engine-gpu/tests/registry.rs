//! The model registry's load / evict policy on fake loaders, a fake probe and a manual clock
//! (policy in section 3.2).

mod common;

use std::sync::Arc;
use std::time::Duration;

use common::{MIB, SECOND, World};
use ot_engine_core::{Class, EngineError, RejectReason};
use ot_engine_gpu::fake::ModelEvent;
use ot_engine_gpu::{Clock, ModelId, ModelState, RegistryError, Residency, RunError, UnitError};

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

/// An idle model holds twice its measured load time, at most `registry.min_residency_s` (120 s):
/// "a" loads in 100 s, so it holds the whole 120 s.
#[test]
fn a_lazy_model_holds_twice_its_load_time_at_most_the_minimum_residency() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 6_000, 100);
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
    // "a" loads in 60 s, so its own hold (120 s) outlasts c's waiver.
    w.model("a", Residency::Lazy, 6_000, 60);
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
            // A retryable busy answer (the backend backs off), never UNAVAILABLE (REALAPP bug 1:
            // the backend failed the file after two infrastructure requeues).
            assert!(matches!(
                EngineError::from(e),
                EngineError::ResourceExhausted {
                    reason: RejectReason::DeviceBytes,
                    ..
                }
            ));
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
    // A queued item of "a": only work in flight holds a model past the load wait.
    let queued = w.reg.work(&ModelId::new("a")).unwrap();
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
                // Nothing idle will become evictable by itself: the busy hint.
                EngineError::ResourceExhausted {
                    reason: RejectReason::DeviceBytes,
                    retry_after,
                } => assert_eq!(retry_after, SECOND),
                other => panic!("expected ResourceExhausted, got {other:?}"),
            }
        }
        other => panic!("expected ResourceExhausted, got {other:?}"),
    }
    assert_eq!(w.state("a"), Some(ModelState::Ready));
    drop(queued);
}

#[test]
fn eviction_takes_the_lowest_class_first_then_the_least_recently_used() {
    let w = World::new(&[]).unwrap();
    // A backfill model (toxicity) goes before a bulk one, an interactive one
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

/// One idle reaper per registry: every holder shares it, it unloads an idle lazy model on its own
/// thread, and it stops once nothing holds it (the next caller starts a new one).
#[test]
fn the_registry_runs_one_shared_idle_reaper() {
    let w = World::new(&[]).unwrap();
    w.model("idle", Residency::Lazy, 1_000, 1);
    w.load("idle").unwrap();
    w.clock.advance(600 * SECOND);
    let first = w.reg.idle_reaper(Duration::from_millis(1)).unwrap();
    let second = w.reg.idle_reaper(Duration::from_secs(900)).unwrap();
    assert!(Arc::ptr_eq(&first, &second), "one reaper per registry");
    assert_eq!(
        second.idle(),
        Duration::from_millis(1),
        "the running limit stays"
    );
    let give_up = std::time::Instant::now() + Duration::from_secs(5);
    while w.state("idle") != Some(ModelState::Absent) {
        assert!(
            std::time::Instant::now() < give_up,
            "the reaper did not unload it"
        );
        std::thread::sleep(Duration::from_millis(5));
    }
    drop((first, second));
    let third = w.reg.idle_reaper(Duration::from_secs(900)).unwrap();
    assert_eq!(
        third.idle(),
        Duration::from_secs(900),
        "a stopped reaper is replaced"
    );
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
    // "a" has work in flight, so it stays whatever the request has waited.
    let queued = w.reg.work(&ModelId::new("a")).unwrap();
    let since = w.clock.now();
    w.clock.advance(30 * SECOND);
    let answer = w
        .reg
        .acquire_waiting(&ModelId::new("c"), since, Duration::from_millis(5));
    assert!(
        matches!(answer, Err(RegistryError::ResourceExhausted { .. })),
        "{answer:?}"
    );
    assert_eq!(w.state("a"), Some(ModelState::Ready));
    drop(queued);
}

#[test]
fn unregister_unloads_an_idle_lazy_model_and_forgets_it() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 4_000, 1);
    w.model("b", Residency::Lazy, 2_000, 1);
    w.load("a").unwrap();
    let before = w.gov.available_bytes();

    w.reg.unregister(&ModelId::new("a")).unwrap();
    w.reg.unregister(&ModelId::new("b")).unwrap();

    assert_eq!(w.state("a"), None);
    assert_eq!(w.state("b"), None);
    assert_eq!(w.gov.available_bytes(), before + 4_000 * MIB);
    assert!(w.log().contains(&"unload a".to_owned()));
    assert!(matches!(
        w.reg.acquire(&ModelId::new("a"), w.clock.now()),
        Err(RegistryError::Unknown(_))
    ));
}

#[test]
fn unregister_keeps_a_model_with_work_or_pinned() {
    let w = World::new(&[]).unwrap();
    w.model("a", Residency::Lazy, 4_000, 1);
    w.model("p", Residency::Pinned, 2_000, 1);
    w.reg.load_pinned().unwrap();
    let queued = w.reg.work(&ModelId::new("a")).unwrap();

    assert!(matches!(
        w.reg.unregister(&ModelId::new("a")),
        Err(RegistryError::InUse(_))
    ));
    assert!(matches!(
        w.reg.unregister(&ModelId::new("p")),
        Err(RegistryError::InUse(_))
    ));
    assert!(matches!(
        w.reg.unregister(&ModelId::new("nope")),
        Err(RegistryError::Unknown(_))
    ));
    drop(queued);
    w.reg.unregister(&ModelId::new("a")).unwrap();
    assert_eq!(w.state("p"), Some(ModelState::Ready));
}

/// A batch class halved by an OOM doubles back after a run of successful units at the cap
/// (review plan GS-R R3): one tight moment does not cut the batch for the rest of the process.
#[test]
fn a_shrunk_batch_class_grows_back_after_a_run_of_successful_units() {
    let w = World::new(&[]).unwrap();
    w.model("m", Residency::Pinned, 4_000, 1);
    w.reg.load_pinned().unwrap();
    let handle = w.reg.acquire(&ModelId::new("m"), w.clock.now()).unwrap();
    let mut calls = 0;
    let first: Result<(), RunError<String>> = w.reg.run_unit(&handle, 16, |_, _| {
        calls += 1;
        if calls == 1 {
            Err(UnitError::OutOfMemory)
        } else {
            Ok(())
        }
    });
    first.unwrap();
    let cap = || w.gov.class_cap(&ModelId::new("m")).get();
    assert_eq!(cap(), 8);
    // REGROW_AFTER (32) successful units at the cap.
    for _ in 1..32 {
        let ok: Result<(), RunError<String>> = w.reg.run_unit(&handle, 8, |_, _| Ok(()));
        ok.unwrap();
    }
    assert_eq!(cap(), 8, "not before the run is complete");
    let ok: Result<(), RunError<String>> = w.reg.run_unit(&handle, 8, |_, _| Ok(()));
    ok.unwrap();
    assert_eq!(cap(), 16);
}
