//! An idle model's minimum residency holds a load back for at most `admission.load_wait_s`: at
//! the end of the wait the idle model gives way, so a load is never refused for memory an idle
//! model holds. Past failures (M-4, RTX 3080 Ti, 2026-12-08), both with a model that had never
//! loaded in the process and so had no measured load time to lift the residency with:
//!
//! - batch Parakeet beside a live streaming session: `parakeet-tdt-0_6b-v3 could not be loaded
//!   within admission.load_wait_s: it needs 1200 MiB ... 9314 MiB are leased and 5381 MiB of
//!   those could be given back`, 136 times in ten minutes, while the slot's Whisper (3023 MiB,
//!   lazy, the only idle model) stayed resident; batch completed nothing
//!   while the session was open;
//! - on-demand Whisper medium: `needs 5695 MiB; budget 9688, 7851 leased, 5139 could be given
//!   back`, refused while idle on-demand models held the card.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use common::{MIB, SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::{Clock, ModelId, ModelState, RegistryError, Residency};

/// The M-4 card scaled to the 10 000 MiB world: pinned diarization, a live streaming model held
/// by its open session, and the slot's Whisper idle but recently used; batch Parakeet needs
/// 1 200 MiB and only Whisper's 3 000 can make room.
fn parakeet_beside_live() -> (World, ot_engine_gpu::WorkGuard) {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model_as("speakrs", Class::Bulk, Residency::Pinned, (3_900, 1));
    w.model_as("nemotron", Class::Live, Residency::Lazy, (2_400, 1));
    // Whisper loads in 60 s here, so its own hold (twice that, at most 120 s) and Parakeet's
    // estimated load (1 200 MiB at the card's last rate, 3 000 MiB / 60 s) both outlast the wait.
    w.model_as("whisper", Class::Interactive, Residency::Lazy, (3_000, 60));
    w.model_as("parakeet", Class::Bulk, Residency::Lazy, (1_200, 3));
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    w.load("nemotron").unwrap_or_else(|e| unreachable!("{e}"));
    let session = w
        .reg
        .work(&ModelId::new("nemotron"))
        .unwrap_or_else(|e| unreachable!("{e}"));
    w.load("whisper").unwrap_or_else(|e| unreachable!("{e}"));
    (w, session)
}

#[test]
fn batch_parakeet_beside_live_gets_the_idle_whisper_s_room_at_the_load_wait() {
    let (w, _session) = parakeet_beside_live();
    let since = w.clock.now();
    // Inside the wait Whisper keeps its minimum residency: Parakeet has never loaded, so no
    // measured load time lifts it sooner.
    w.clock.advance(10 * SECOND);
    assert!(matches!(
        w.reg.acquire(&ModelId::new("parakeet"), since),
        Err(RegistryError::Wait { .. })
    ));
    // Whisper is used again just before the wait ends, so its minimum residency runs on.
    drop(w.reg.work(&ModelId::new("whisper")));
    w.clock.advance(20 * SECOND);
    w.reg
        .acquire(&ModelId::new("parakeet"), since)
        .map(drop)
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.state("parakeet"), Some(ModelState::Ready));
    assert_eq!(w.state("whisper"), Some(ModelState::Absent));
    assert_eq!(
        w.state("nemotron"),
        Some(ModelState::Ready),
        "its session holds it"
    );
    assert_eq!(w.state("speakrs"), Some(ModelState::Ready));
}

#[test]
fn a_waiting_acquire_loads_once_the_idle_model_gives_way() {
    let (w, _session) = parakeet_beside_live();
    let since = w.clock.now();
    w.clock.advance(30 * SECOND);
    let handle = w
        .reg
        .acquire_waiting(
            &ModelId::new("parakeet"),
            since,
            std::time::Duration::from_millis(5),
        )
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(handle.id(), &ModelId::new("parakeet"));
    assert_eq!(
        w.gov.available_bytes(),
        (10_000 - 3_900 - 2_400 - 1_200) * MIB
    );
}

#[test]
fn a_model_with_work_in_flight_never_gives_way_even_at_the_load_wait() {
    let (w, _session) = parakeet_beside_live();
    let _detecting = w
        .reg
        .work(&ModelId::new("whisper"))
        .unwrap_or_else(|e| unreachable!("{e}"));
    let since = w.clock.now();
    w.clock.advance(31 * SECOND);
    assert!(matches!(
        w.reg.acquire(&ModelId::new("parakeet"), since),
        Err(RegistryError::ResourceExhausted { .. })
    ));
    assert_eq!(w.state("whisper"), Some(ModelState::Ready));
}
