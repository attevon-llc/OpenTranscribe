//! A batch load reclaims what can be given back now, and nothing else. RR13 step 5d (RTX 3080 Ti,
//! two live sessions beside 10 then 20 batch uploads, `.claude/tmp/rr13/lease/engine-full.log`):
//!
//! - `parakeet-tdt-0_6b-v3 could not be loaded within admission.load_wait_s: it needs 2224 MiB
//!   ... 8315 MiB are leased and 2388 MiB of those could be given back`, 147 times. The 2388 MiB
//!   were the live Nemotron's weights (2358 MiB, held by its two sessions) and a live-session
//!   lease: nothing the registry may evict. The free room was 2070 MiB, 154 short.
//! - The only idle model, Whisper turbo (1979 MiB, interactive), was unloaded for that load 53
//!   times (`model unloaded ... reason room`) and reloaded by its own next request each time,
//!   though unloading it never made room.
//!
//! The 3080 Ti card scaled to the 10 000 MiB world: what was pinned or fixed (diarization, its
//! live copy, the encoder arena, gender) is one pinned model.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::time::Duration;

use common::{MIB, SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::{Clock, ModelId, ModelState, RegistryError, Residency, RunError, WorkGuard};

const PINNED_MIB: u64 = 5_600;
const NEMOTRON_MIB: u64 = 2_350;
const TURBO_MIB: u64 = 1_950;
const PARAKEET_MIB: u64 = 2_224;

/// `pinned_mib` pinned, the live Nemotron loaded and held by its session, turbo loaded and
/// idle, Parakeet absent.
fn card(pinned_mib: u64) -> (World, WorkGuard) {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model_as("pinned", Class::Bulk, Residency::Pinned, (pinned_mib, 1));
    w.model_as("nemotron", Class::Live, Residency::Lazy, (NEMOTRON_MIB, 1));
    w.model_as("turbo", Class::Interactive, Residency::Lazy, (TURBO_MIB, 2));
    w.model_as("parakeet", Class::Bulk, Residency::Lazy, (PARAKEET_MIB, 3));
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    w.load("nemotron").unwrap_or_else(|e| unreachable!("{e}"));
    let session = w
        .reg
        .work(&ModelId::new("nemotron"))
        .unwrap_or_else(|e| unreachable!("{e}"));
    w.load("turbo").unwrap_or_else(|e| unreachable!("{e}"));
    (w, session)
}

fn parakeet(w: &World, since: std::time::Instant) -> Result<(), RegistryError> {
    w.reg.acquire(&ModelId::new("parakeet"), since).map(drop)
}

#[test]
fn an_idle_model_is_not_unloaded_for_a_load_it_cannot_make_room_for() {
    let (w, _session) = card(PINNED_MIB);
    // 9 900 MiB leased; without turbo 2 050 are free, 174 short of Parakeet's 2 224.
    let since = w.clock.now();
    w.clock.advance(10 * SECOND);
    assert!(matches!(
        parakeet(&w, since),
        Err(RegistryError::Wait { .. })
    ));
    w.clock.advance(20 * SECOND);
    match parakeet(&w, since) {
        Err(e @ RegistryError::ResourceExhausted { .. }) => {
            let text = e.to_string();
            assert!(
                text.contains(&format!("{TURBO_MIB} MiB of that is idle now")),
                "the refusal names what could really be given back: {text}"
            );
        }
        other => panic!("expected ResourceExhausted, got {other:?}"),
    }
    assert_eq!(w.state("turbo"), Some(ModelState::Ready));
    assert!(
        !w.log().contains(&"unload turbo".to_owned()),
        "{:?}",
        w.log()
    );
    assert_eq!(
        w.state("nemotron"),
        Some(ModelState::Ready),
        "its session holds it"
    );
}

#[test]
fn a_batch_load_reclaims_cached_workspaces_and_idle_models_together() {
    let (w, session) = card(PINNED_MIB - 300);
    // The live model at work caches a 300 MiB workspace between its units.
    let handle = w
        .reg
        .acquire(&ModelId::new("nemotron"), w.clock.now())
        .unwrap_or_else(|e| unreachable!("{e}"));
    let ran: Result<(), RunError<String>> = w.reg.run_unit(&handle, 3, |_, _| Ok(()));
    ran.unwrap_or_else(|e| unreachable!("{e}"));
    // 9 900 MiB leased: turbo alone leaves Parakeet 174 MiB short, the workspace closes the gap.
    let since = w.clock.now();
    w.clock.advance(10 * SECOND);
    parakeet(&w, since).unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.state("parakeet"), Some(ModelState::Ready));
    assert_eq!(w.state("turbo"), Some(ModelState::Absent));
    assert_eq!(
        w.state("nemotron"),
        Some(ModelState::Ready),
        "work in flight"
    );
    assert_eq!(
        w.gov.available_bytes(),
        (10_000 - (PINNED_MIB - 300) - NEMOTRON_MIB - PARAKEET_MIB) * MIB
    );
    drop((handle, session));
}

#[test]
fn a_batch_load_never_takes_the_live_reserve() {
    let (w, _session) = card(PINNED_MIB - 200);
    // 9 700 MiB leased: turbo's room would make 2 250 free, enough for Parakeet, but 100 of it
    // are the live reserve, which no batch lease may take.
    w.gov.set_live_reserve(100 * MIB);
    let since = w.clock.now();
    w.clock.advance(30 * SECOND);
    assert!(matches!(
        parakeet(&w, since),
        Err(RegistryError::ResourceExhausted { .. })
    ));
    assert_eq!(w.state("turbo"), Some(ModelState::Ready));
    assert_eq!(w.state("parakeet"), Some(ModelState::Absent));
    assert_eq!(w.gov.available_bytes(), 200 * MIB, "the reserve is intact");
}

/// Many jobs waiting for one model share its one load: none starts a load of its own, and all
/// are served when it is ready.
#[test]
fn one_load_serves_every_request_that_waited_for_it() {
    let (w, session) = card(PINNED_MIB);
    let since = w.clock.now();
    std::thread::scope(|s| {
        let waiters: Vec<_> = (0..4)
            .map(|_| {
                let reg = w.reg.clone();
                s.spawn(move || {
                    reg.acquire_waiting(&ModelId::new("parakeet"), since, Duration::from_millis(5))
                })
            })
            .collect();
        std::thread::sleep(Duration::from_millis(50));
        // The session ends; turbo is past its hold, so the next ask makes room.
        drop(session);
        w.clock.advance(5 * SECOND);
        for waiter in waiters {
            let handle = waiter
                .join()
                .unwrap_or_else(|_| unreachable!("a waiter panicked"))
                .unwrap_or_else(|e| unreachable!("{e}"));
            assert_eq!(handle.id(), &ModelId::new("parakeet"));
        }
    });
    let loads = w.log().iter().filter(|l| *l == "load parakeet").count();
    assert_eq!(loads, 1, "{:?}", w.log());
}
