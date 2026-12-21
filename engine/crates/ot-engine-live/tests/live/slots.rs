//! Sequence slots: capacity, no queue, freed on drop, idle sweep.

use std::time::{Duration, Instant};

use ot_engine_live::protocol::LiveEngineKind::{Parakeet, Whisper};
use ot_engine_live::slots::{Busy, SlotTable};

#[test]
fn capacity_n_admits_n_and_the_next_is_busy_at_once() {
    let t = SlotTable::new([(Parakeet, 2), (Whisper, 1)], Duration::from_secs(30));
    let now = Instant::now();
    let a = t.reserve(Parakeet, "a", now).unwrap();
    let _b = t.reserve(Parakeet, "b", now).unwrap();
    assert_eq!(t.reserve(Parakeet, "c", now).unwrap_err(), Busy);
    assert_eq!(
        (t.free(Parakeet), t.free(Whisper), t.free_total()),
        (0, 1, 1)
    );
    assert_eq!((t.capacity(Parakeet), t.capacity(Whisper)), (2, 1));
    let in_use = t.subscribe_in_use();
    assert_eq!(*in_use.borrow(), 2);
    drop(a);
    assert_eq!(*in_use.borrow(), 1);
    assert_eq!(t.free(Parakeet), 1);
    assert!(t.reserve(Parakeet, "c", now).is_ok());
}

#[test]
fn an_idle_slot_is_swept_after_the_idle_limit() {
    let t = SlotTable::new([(Parakeet, 2)], Duration::from_secs(30));
    let t0 = Instant::now();
    let idle = t.reserve(Parakeet, "idle", t0).unwrap();
    let busy = t.reserve(Parakeet, "busy", t0).unwrap();
    t.touch(&busy, t0 + Duration::from_secs(20));
    assert!(t.sweep_idle(t0 + Duration::from_secs(29)).is_empty());
    assert_eq!(
        t.sweep_idle(t0 + Duration::from_secs(31)),
        vec!["idle".to_owned()]
    );
    assert!(!idle.is_held());
    assert!(busy.is_held());
    assert_eq!(t.free(Parakeet), 1);
    drop(idle);
    assert_eq!(
        t.free(Parakeet),
        1,
        "dropping a swept lease frees nothing twice"
    );
}

/// A kind whose model has no room on the card offers no slot and refuses a reservation, so the
/// API places the session on the offline model; once the room is back, its slots are free again.
#[test]
fn a_gated_kind_without_room_offers_no_slot_and_is_busy() {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};

    use ot_engine_live::protocol::LiveEngineKind::NvidiaStreaming;

    let t = SlotTable::new(
        [(NvidiaStreaming, 4), (Whisper, 1)],
        Duration::from_secs(30),
    );
    let room = Arc::new(AtomicBool::new(false));
    let seen = Arc::clone(&room);
    t.gate(NvidiaStreaming, move || seen.load(Ordering::SeqCst));
    let now = Instant::now();
    assert_eq!(
        (t.free(NvidiaStreaming), t.free(Whisper), t.free_total()),
        (0, 1, 1)
    );
    assert_eq!(t.reserve(NvidiaStreaming, "a", now).unwrap_err(), Busy);
    assert!(t.reserve(Whisper, "b", now).is_ok());
    room.store(true, Ordering::SeqCst);
    assert_eq!(t.free(NvidiaStreaming), 4);
    assert!(t.reserve(NvidiaStreaming, "c", now).is_ok());
}
