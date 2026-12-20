//! Making room for a load whose adapter leases more than its weights: the shared encoder arena
//! the text models open on a card's first load (a past failure: the search embedder answered
//! "out of device memory while loading" for hours while an idle Whisper held the budget).

// Shared with tests/registry.rs, which uses the rest of it.
#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use common::{FakeModel, MIB, SECOND, World};
use ot_engine_core::{Class, EngineError, RejectReason};
use ot_engine_gpu::fake::ModelEvent;
use ot_engine_gpu::{
    Clock, EvictingGovernor, FailureReason, Governor, Lease, LoadError, LoadedModel, ModelId,
    ModelLoader, ModelState, RegistryError, Residency,
};

/// A text model: 90 MiB of weights, and on the first load of any text model the shared arena,
/// leased from the governor by the adapter itself (as `CudaPlacement` does).
struct ArenaLoader {
    gov: Arc<EvictingGovernor>,
    arena_mib: u64,
    arena: Arc<Mutex<Option<Lease>>>,
    log: Arc<Mutex<Vec<String>>>,
    /// Whether it says what its load leases ([`ModelLoader::load_bytes`]) and leases the arena
    /// as the fixed lease it is; the adapters before the fix did neither.
    declares: bool,
}

impl ArenaLoader {
    fn new(w: &World, arena_mib: u64) -> Self {
        Self {
            gov: Arc::clone(&w.gov),
            arena_mib,
            arena: Arc::default(),
            log: Arc::clone(&w.log),
            declares: false,
        }
    }

    fn declaring(w: &World, arena_mib: u64) -> Self {
        Self {
            declares: true,
            ..Self::new(w, arena_mib)
        }
    }

    fn arena_held(&self) -> bool {
        self.arena
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .is_some()
    }

    fn push(&self, line: &str) {
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(line.to_owned());
    }
}

impl ModelLoader for ArenaLoader {
    fn weights_bytes(&self) -> u64 {
        90 * MIB
    }

    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load_bytes(&self) -> u64 {
        if self.declares && !self.arena_held() {
            self.arena_mib * MIB
        } else {
            0
        }
    }

    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.push("try embed");
        let mut arena = self.arena.lock().unwrap_or_else(PoisonError::into_inner);
        if arena.is_none() {
            let id = ModelId::new("encoder-arena");
            let bytes = self.arena_mib * MIB;
            let lease = if self.declares {
                self.gov.lease_fixed(&id, bytes)
            } else {
                self.gov.lease_workspace(&id, bytes)
            }
            .map_err(|_| LoadError::OutOfMemory)?;
            *arena = Some(lease);
        }
        self.push("load embed");
        Ok(Arc::new(FakeModel))
    }

    fn unload(&self, _model: Arc<dyn LoadedModel>) {
        self.push("unload embed");
    }
}

/// An idle lazy Whisper holds 6 000 of the 10 000 MiB; the embedder needs 90 MiB of weights
/// and a 4 000 MiB arena. The registry must evict Whisper and load the embedder, not answer
/// "out of device memory".
#[test]
fn a_load_that_runs_out_of_memory_evicts_idle_models_and_loads() {
    let w = World::new(&[]).unwrap();
    w.model_as("whisper", Class::Interactive, Residency::Lazy, (6_000, 1));
    w.register(
        "embed",
        Class::Interactive,
        Residency::Lazy,
        Arc::new(ArenaLoader::new(&w, 4_000)),
    );
    w.load("whisper").unwrap();
    w.clock.advance(300 * SECOND);
    w.load("embed").unwrap();
    assert_eq!(w.state("embed"), Some(ModelState::Ready));
    assert_eq!(w.state("whisper"), Some(ModelState::Absent));
    let log = w.log();
    let unload = log.iter().position(|l| l == "unload whisper");
    let load = log.iter().position(|l| l == "load embed");
    assert!(unload < load, "{log:?}");
}

/// A pinned 4 000 MiB diarizer, a lazy embedder that needs 4 000 MiB more, and another process
/// holding 3 000 MiB: the embedder cannot be loaded.
fn pinned_diar_and_blocked_embed() -> Result<World, Box<dyn std::error::Error>> {
    let w = World::new(&[])?;
    w.model_as("diar", Class::Bulk, Residency::Pinned, (4_000, 1));
    w.register(
        "embed",
        Class::Interactive,
        Residency::Lazy,
        Arc::new(ArenaLoader::new(&w, 4_000)),
    );
    w.reg.load_pinned()?;
    w.gov.observe_external(3_000 * MIB);
    Ok(w)
}

/// Nothing on the card can be evicted (a pinned model, and another process holding 3 000 MiB):
/// the answer is a retryable wait, then `RESOURCE_EXHAUSTED` with a retry hint, never a sticky
/// load failure; once the other process frees its memory the next request loads.
#[test]
fn a_load_that_cannot_fit_waits_and_loads_once_memory_frees() {
    let w = pinned_diar_and_blocked_embed().unwrap();
    let since = w.clock.now();
    match w.reg.acquire(&ModelId::new("embed"), since) {
        Err(RegistryError::Wait { retry_after, .. }) => assert!(retry_after > Duration::ZERO),
        other => panic!("expected Wait, got {other:?}"),
    }
    assert_eq!(w.state("embed"), Some(ModelState::Absent));
    w.clock.advance(30 * SECOND);
    match w.reg.acquire(&ModelId::new("embed"), since) {
        Err(e @ RegistryError::ResourceExhausted { .. }) => assert!(matches!(
            EngineError::from(e),
            EngineError::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                ..
            }
        )),
        other => panic!("expected ResourceExhausted, got {other:?}"),
    }
    // The other process exits: the budget follows, and the next request loads.
    w.gov.observe_external(0);
    w.load("embed").unwrap();
    assert_eq!(w.state("embed"), Some(ModelState::Ready));
    assert_eq!(w.state("diar"), Some(ModelState::Ready));
}

/// An adapter that declares its arena gets room for it before its load runs: one load, after
/// the eviction, and no allocation refused on the way.
#[test]
fn the_registry_makes_room_for_what_a_load_leases_beyond_its_weights() {
    let w = World::new(&[]).unwrap();
    w.model_as("whisper", Class::Interactive, Residency::Lazy, (6_000, 1));
    let embed = Arc::new(ArenaLoader::declaring(&w, 4_000));
    w.register(
        "embed",
        Class::Interactive,
        Residency::Lazy,
        Arc::clone(&embed) as _,
    );
    w.load("whisper").unwrap();
    w.clock.advance(300 * SECOND);
    w.load("embed").unwrap();
    assert!(embed.arena_held());
    assert_eq!(
        w.log(),
        ["load whisper", "unload whisper", "try embed", "load embed"].map(String::from)
    );
    // The arena is held for good: the second text load needs only its weights.
    assert_eq!(embed.load_bytes(), 0);
}

/// A load that did not succeed is in the registry's health (and its events) until one does.
#[test]
fn a_load_that_did_not_succeed_is_reported_until_one_does() {
    let w = pinned_diar_and_blocked_embed().unwrap();
    let embed = ModelId::new("embed");
    let health = |w: &World| {
        w.reg
            .health()
            .into_iter()
            .find(|(id, _)| *id == embed)
            .map(|(_, h)| h)
            .unwrap()
    };
    assert!(health(&w).failure.is_none());
    assert!(w.load("embed").is_err());
    let failed = health(&w);
    assert_eq!(failed.state, ModelState::Absent);
    assert_eq!(failed.class, Class::Interactive);
    let failure = failed.failure.unwrap();
    assert_eq!(failure.reason, FailureReason::OutOfMemory);
    assert!(failure.message.contains("embed"), "{}", failure.message);
    assert!(w.events.events().contains(&ModelEvent::LoadFailed(
        "embed".into(),
        FailureReason::OutOfMemory
    )));
    w.gov.observe_external(0);
    w.load("embed").unwrap();
    let healthy = health(&w);
    assert_eq!(healthy.state, ModelState::Ready);
    assert!(healthy.failure.is_none());
}
