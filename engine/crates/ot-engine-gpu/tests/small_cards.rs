//! Who gets the room on a card too small to hold every model at once, on fake loaders: the
//! profiles' figures for a 12 GB card (`rtx3080ti-12g`: 11 908 MiB, 6967 pinned for the
//! diarization and gender models, headroom, the arena, the live copy and reserve) and a 4 GB-like
//! budget (`vram-4g`: 3716 MiB, recognition only, a light Whisper). The Whisper lane is the
//! profiles' 2852 MiB (turbo) or 2191 MiB (small), the streaming model 2358 MiB.
//!
//! - [`ModelRegistry::has_room`]: the streaming model has room only beside the chosen offline
//!   model (owner ruling 2026-12-21): the kept Whisper model's room is never counted as free, and
//!   while the chosen model is off the card its load is set aside. That is what the live engine
//!   offers a streaming slot on; otherwise live captions run on the chosen offline model.
//! - The recognition models (the exclusive groups: Whisper, the streaming model) yield first: an
//!   idle one gives way at once to any other model's load (search embeddings, PII and redaction
//!   detectors), it is evicted before any of them, and its own load never evicts one of them
//!   inside its hold. The pinned diarization and voiceprint models never move.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::sync::Arc;

use common::{SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::fake::ManualClock;
use ot_engine_gpu::{
    Clock, Group, Keep, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelSpec, ModelState,
    RegistryError, Residency,
};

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
    recognition(&w, "whisper", Class::Interactive, whisper_mb, Keep::Chosen);
    recognition(&w, "streaming", Class::Live, STREAMING, Keep::WhileUsed);
    w
}

/// A recognition model: lazy, in its own exclusive group as the engine registers them.
fn recognition(w: &World, name: &'static str, class: Class, mib: u64, keep: Keep) {
    w.reg
        .register_exclusive(
            ModelSpec {
                id: ModelId::new(name),
                residency: Residency::Lazy,
                loader: Arc::new(Sized(mib, Arc::clone(&w.clock))),
            },
            class,
            Group::new(name, keep),
        )
        .unwrap_or_else(|e| unreachable!("{e}"));
}

/// Takes `.0` MiB and loads in two seconds of the manual clock, so it holds four after its use.
struct Sized(u64, Arc<ManualClock>);

impl ModelLoader for Sized {
    fn weights_bytes(&self) -> u64 {
        self.0 * common::MIB
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.1.advance(2 * SECOND);
        Ok(Arc::new(common::FakeModel))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {}
}

fn streaming_room(w: &World) -> bool {
    w.reg.has_room(&ModelId::new("streaming"))
}

/// 12 GB with turbo chosen: 11 908 - 6967 pinned leaves 4941 MiB, and turbo (2852) beside the
/// streaming model (2358) needs 5210, 269 short. So the streaming model never has room beside the
/// chosen model: not while turbo is off the card (its room is set aside), not while it transcribes,
/// not while it is idle; live captions run on turbo. A streaming load never evicts it either.
#[test]
fn on_12_gb_with_turbo_chosen_the_streaming_model_never_takes_its_room() {
    let w = card(11_908, PINNED_12G, TURBO);
    assert!(w.reg.keep(&ModelId::new("whisper")));
    assert!(
        !streaming_room(&w),
        "turbo's room is set aside while it is off the card"
    );
    let file = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap();
    assert!(!streaming_room(&w), "turbo transcribes");
    drop(file);
    w.clock.advance(3_600 * SECOND);
    assert!(!streaming_room(&w), "turbo is idle and still kept");
    let (streaming, asked) = (ModelId::new("streaming"), w.clock.now());
    match w.reg.acquire(&streaming, asked) {
        Err(RegistryError::Wait { .. }) => {}
        other => panic!("expected Wait, got {other:?}"),
    }
    // Past the load wait, when every hold is waived, the kept model still does not give way.
    w.clock.advance(60 * SECOND);
    match w.reg.acquire(&streaming, asked) {
        Err(RegistryError::ResourceExhausted { .. }) => {}
        other => panic!("expected ResourceExhausted, got {other:?}"),
    }
    assert_eq!(w.state("whisper"), Some(ModelState::Ready));
    assert_eq!(w.state("streaming"), Some(ModelState::Absent));
}

/// 12 GB with small chosen: 4941 - 2191 = 2750 MiB beside it takes the streaming model's 2358,
/// whether small is on the card or not, and both stay.
#[test]
fn on_12_gb_with_small_chosen_the_streaming_model_loads_beside_it() {
    let w = card(11_908, PINNED_12G, SMALL);
    assert!(w.reg.keep(&ModelId::new("whisper")));
    assert!(
        streaming_room(&w),
        "room beside small while it is off the card"
    );
    w.load("whisper").unwrap();
    assert!(streaming_room(&w));
    w.load("streaming").unwrap();
    assert_eq!(w.state("whisper"), Some(ModelState::Ready));
    assert_eq!(w.state("streaming"), Some(ModelState::Ready));
}

/// 12 GB with small chosen and an idle embedder beside it: the streaming load makes its room from
/// the embedder, never from small, though small (a recognition model) is first in the eviction
/// order of every other load.
#[test]
fn on_12_gb_a_streaming_load_evicts_an_embedder_and_never_the_chosen_whisper() {
    let w = card(11_908, PINNED_12G, SMALL);
    w.model_as("embedder", Class::Interactive, Residency::Lazy, (2_000, 1));
    assert!(w.reg.keep(&ModelId::new("whisper")));
    w.load("whisper").unwrap();
    w.load("embedder").unwrap();
    w.clock.advance(10 * SECOND);
    w.load("streaming").unwrap();
    assert_eq!(w.state("whisper"), Some(ModelState::Ready));
    assert_eq!(w.state("embedder"), Some(ModelState::Absent));
}

/// 4 GB-like: small (2191) and the streaming model (2358) never fit together in 3716 MiB, so the
/// streaming model never has room and live captions run on small, at work or idle.
#[test]
fn on_a_4_gb_like_card_streaming_never_has_room_beside_the_chosen_whisper() {
    let w = card(3716, 0, SMALL);
    assert!(w.reg.keep(&ModelId::new("whisper")));
    assert!(!streaming_room(&w));
    let file = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap();
    assert!(!streaming_room(&w));
    drop(file);
    w.clock.advance(3_600 * SECOND);
    assert!(!streaming_room(&w));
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

/// 12 GB: a search embedding (or reranker) load does not wait behind an idle Whisper model that
/// was used a moment ago: the recognition model yields at once, the pinned diarization and
/// voiceprint models keep their room.
#[test]
fn on_12_gb_an_embedder_takes_an_idle_whispers_room_at_once() {
    let w = card(11_908, PINNED_12G, TURBO);
    w.model_as("embedder", Class::Interactive, Residency::Lazy, (2_500, 1));
    w.load("whisper").unwrap();
    w.load("embedder").unwrap();
    assert_eq!(w.state("whisper"), Some(ModelState::Absent));
    assert_eq!(w.state("pinned"), Some(ModelState::Ready));
}

/// 12 GB: while Whisper transcribes a file the streaming model has no room beside it, and the
/// other work still loads: an embedder in the free room, then a PII detector in the room of an
/// idle Parakeet model used a moment ago. The recognition models yield first, so the detector
/// (backfill, the lowest class) does not wait out the Parakeet model's hold; voiceprints (the
/// pinned speakrs lease) never lose their room.
#[test]
fn on_12_gb_embedding_and_pii_still_load_while_whisper_transcribes() {
    let w = card(11_908, PINNED_12G, TURBO);
    recognition(&w, "parakeet", Class::Bulk, 1_000, Keep::Idle);
    w.model_as("embedder", Class::Interactive, Residency::Lazy, (1_000, 1));
    w.model_as("pii", Class::Backfill, Residency::Lazy, (900, 1));
    w.load("parakeet").unwrap();
    let file = w
        .reg
        .acquire(&ModelId::new("whisper"), w.clock.now())
        .unwrap();
    assert!(!w.reg.has_room(&ModelId::new("streaming")));
    // 4941 - 1000 - 2852 = 1089 MiB free: the embedder fits, the detector needs Parakeet's room.
    w.load("embedder").unwrap();
    w.load("pii").unwrap();
    assert_eq!(w.state("parakeet"), Some(ModelState::Absent));
    assert_eq!(w.state("whisper"), Some(ModelState::Ready));
    assert_eq!(w.state("pinned"), Some(ModelState::Ready));
    drop(file);
}

/// 4 GB-like: a PII detector used a moment ago is not thrown out for a Whisper load: the
/// recognition model waits out the detector's hold instead of outranking it.
#[test]
fn on_a_4_gb_like_card_whisper_waits_for_a_pii_detectors_hold() {
    let w = card(3716, 0, SMALL);
    w.model_as("pii", Class::Backfill, Residency::Lazy, (1_600, 1));
    w.load("pii").unwrap();
    match w.load("whisper") {
        Err(RegistryError::Wait { .. }) => {}
        other => panic!("expected Wait, got {other:?}"),
    }
    assert_eq!(w.state("pii"), Some(ModelState::Ready));
    // Past the detector's hold, Whisper takes the room.
    w.clock.advance(10 * SECOND);
    w.load("whisper").unwrap();
    assert_eq!(w.state("pii"), Some(ModelState::Absent));
}

/// 4 GB-like: once Whisper is idle, a detector's load takes its room at once.
#[test]
fn on_a_4_gb_like_card_an_idle_whisper_gives_way_to_a_detector_at_once() {
    let w = card(3716, 0, SMALL);
    w.model_as("pii", Class::Backfill, Residency::Lazy, (1_600, 1));
    w.load("whisper").unwrap();
    w.load("pii").unwrap();
    assert_eq!(w.state("whisper"), Some(ModelState::Absent));
}

/// A Parakeet deployment's chosen model is the offline model a live session must leave room for
/// (owner ruling 2026-12-21 covers any chosen primary model): on 12 GB with Parakeet chosen
/// (3780 MiB resident) the streaming model has no room beside it, and its load never evicts it.
#[test]
fn on_12_gb_with_parakeet_chosen_the_streaming_model_never_takes_its_room() {
    let w = card(11_908, PINNED_12G, TURBO);
    recognition(&w, "parakeet", Class::Bulk, 3_780, Keep::Chosen);
    assert!(w.reg.keep(&ModelId::new("parakeet")));
    assert!(
        !streaming_room(&w),
        "Parakeet's room is set aside while it is off the card"
    );
    w.load("parakeet").unwrap();
    w.clock.advance(3_600 * SECOND);
    assert!(!streaming_room(&w), "idle and kept");
    let asked = w.clock.now();
    w.clock.advance(60 * SECOND);
    assert!(w.reg.acquire(&ModelId::new("streaming"), asked).is_err());
    assert_eq!(w.state("parakeet"), Some(ModelState::Ready));
    assert!(
        w.reg.evict_idle(900 * SECOND).is_empty(),
        "the reaper keeps it too"
    );
}
