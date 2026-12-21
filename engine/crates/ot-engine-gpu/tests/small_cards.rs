//! Who gets the room on a card too small to hold every model at once, on fake loaders: the
//! profiles' figures for a 12 GB card (`rtx3080ti-12g`: 11 908 MiB, 6967 pinned for the
//! diarization and gender models, headroom, the arena, the live copy and reserve) and a 4 GB-like
//! budget (`vram-4g`: 3716 MiB, recognition only, a light Whisper). The Whisper lane is the
//! profiles' 2852 MiB (turbo) or 2191 MiB (small), the streaming model 2358 MiB.
//!
//! [`ModelRegistry::has_room`]: the streaming model has room only when the card holds it now or
//! can free it without stopping work, which is what the live engine advertises a streaming slot
//! on; otherwise live captions run on the offline model.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use common::{SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::{Clock, ModelId, ModelState, Residency};

const PINNED_12G: u64 = 6967;
const TURBO: u64 = 2852;
const SMALL: u64 = 2191;
const STREAMING: u64 = 2358;

/// A card of `budget_mb` with `pinned_mb` loaded at start, an offline Whisper model of
/// `whisper_mb` and the streaming model, both lazy.
fn card(budget_mb: u64, pinned_mb: u64, whisper_mb: u64) -> World {
    let w = World::with_budget(budget_mb, &[]).unwrap_or_else(|e| unreachable!("{e}"));
    if pinned_mb > 0 {
        w.model("pinned", Residency::Pinned, pinned_mb, 1);
        w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    }
    w.model_as(
        "whisper",
        Class::Interactive,
        Residency::Lazy,
        (whisper_mb, 2),
    );
    w.model_as("streaming", Class::Live, Residency::Lazy, (STREAMING, 1));
    w
}

fn streaming_room(w: &World) -> bool {
    w.reg.has_room(&ModelId::new("streaming"))
}

#[test]
fn on_12_gb_the_streaming_model_has_room_only_while_whisper_can_give_way() {
    let w = card(11_908, PINNED_12G, TURBO);
    assert!(streaming_room(&w), "nothing else is loaded");
    let file = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap();
    // 11 908 - 6967 - 2852 = 2089 MiB free, and Whisper is at work: no room, so live captions
    // run on the offline model instead of waiting for the file to end.
    assert!(!streaming_room(&w));
    drop(file);
    // Idle, Whisper gives way to a live load at once (a live session outranks it).
    assert!(streaming_room(&w));
    w.load("streaming").unwrap();
    assert!(streaming_room(&w), "a loaded model always has room");
    assert_eq!(w.state("whisper"), Some(ModelState::Absent));
}

#[test]
fn on_a_4_gb_like_card_streaming_never_sits_beside_a_working_whisper() {
    let w = card(3716, 0, SMALL);
    let file = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap();
    assert!(!streaming_room(&w));
    drop(file);
    w.clock.advance(SECOND);
    assert!(streaming_room(&w));
}

#[test]
fn on_24_gb_both_fit_and_streaming_always_has_room() {
    let w = card(22_028, PINNED_12G, TURBO);
    let _file = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap();
    assert!(streaming_room(&w));
}

#[test]
fn a_model_the_registry_does_not_know_is_not_refused() {
    let w = card(3716, 0, SMALL);
    assert!(w.reg.has_room(&ModelId::new("not-registered")));
}

/// Live captions load the streaming model only while they are used: the last session's end gives
/// it back at once (`release_if_idle`), not after the idle limit; a model still at work stays.
#[test]
fn the_streaming_model_is_given_back_when_its_last_session_ends() {
    let w = card(11_908, PINNED_12G, TURBO);
    let id = ModelId::new("streaming");
    let session = w.reg.acquire(&id, w.clock.now()).unwrap();
    assert!(!w.reg.release_if_idle(&id), "a session still holds it");
    assert_eq!(w.state("streaming"), Some(ModelState::Ready));
    drop(session);
    assert!(w.reg.release_if_idle(&id));
    assert_eq!(w.state("streaming"), Some(ModelState::Absent));
    assert!(!w.reg.release_if_idle(&id), "nothing left to give back");
}
