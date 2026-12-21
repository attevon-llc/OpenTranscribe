//! An exclusive group ([`ot_engine_gpu::ModelRegistry::register_exclusive`]): models that do the
//! same job, of which the card holds one. The Whisper models are one: choosing another model in the
//! app makes it the one that stays loaded, and the one before is given back once its work is done.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::sync::{Arc, PoisonError};

use common::{SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::fake::{ManualClock, ModelEvent};
use ot_engine_gpu::{
    Clock, EvictReason, Group, Keep, Lease, LoadError, LoadedModel, ModelId, ModelLoader,
    ModelSpec, ModelState, Residency,
};

const GROUP: Group = Group::new("whisper", Keep::Chosen);

/// A lazy model of `weights_mib` that loads in one second, in the Whisper group.
fn member(w: &World, name: &'static str, weights_mib: u64) {
    member_of(w, name, weights_mib, GROUP);
}

/// As [`member`], in `group`.
fn member_of(w: &World, name: &'static str, weights_mib: u64, group: Group) {
    let loader: Arc<dyn ModelLoader> = Arc::new(Sized {
        name,
        weights_mib,
        log: Arc::clone(&w.log),
        clock: Arc::clone(&w.clock),
    });
    w.reg
        .register_exclusive(
            ModelSpec {
                id: ModelId::new(name),
                residency: Residency::Lazy,
                loader,
            },
            Class::Interactive,
            group,
        )
        .unwrap_or_else(|e| unreachable!("{e}"));
}

struct Sized {
    name: &'static str,
    weights_mib: u64,
    log: Arc<std::sync::Mutex<Vec<String>>>,
    clock: Arc<ManualClock>,
}

impl ModelLoader for Sized {
    fn weights_bytes(&self) -> u64 {
        self.weights_mib * common::MIB
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.clock.advance(SECOND);
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(format!("load {}", self.name));
        Ok(Arc::new(common::FakeModel))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(format!("unload {}", self.name));
    }
}

#[test]
fn the_next_member_loads_after_the_idle_one_is_given_back_even_with_room_for_both() {
    let w = World::new(&[]).unwrap();
    member(&w, "turbo", 3_000);
    member(&w, "small", 1_000);
    w.load("turbo").unwrap();
    w.clock.advance(10 * SECOND);
    w.load("small").unwrap();
    assert_eq!(w.state("turbo"), Some(ModelState::Absent));
    assert_eq!(w.state("small"), Some(ModelState::Ready));
    assert_eq!(
        w.log(),
        ["load turbo", "unload turbo", "load small"].map(String::from)
    );
    assert!(
        w.events
            .events()
            .contains(&ModelEvent::Evicted("turbo".into(), EvictReason::Room))
    );
}

#[test]
fn a_member_at_work_is_never_given_back_and_goes_once_its_work_is_done() {
    let w = World::new(&[]).unwrap();
    member(&w, "turbo", 3_000);
    member(&w, "small", 1_000);
    let in_flight = w
        .reg
        .acquire(&ModelId::new("turbo"), w.clock.now())
        .unwrap();
    w.clock.advance(10 * SECOND);
    w.load("small").unwrap();
    assert_eq!(w.state("turbo"), Some(ModelState::Ready));
    drop(in_flight);
    // Inside its hold (twice its load time) the drained model stays, so two models asked for in
    // turn do not thrash; the next unit of the chosen one after the hold gives it back.
    w.load("small").unwrap();
    assert_eq!(w.state("turbo"), Some(ModelState::Ready));
    w.clock.advance(10 * SECOND);
    w.load("small").unwrap();
    assert_eq!(w.state("turbo"), Some(ModelState::Absent));
    assert_eq!(w.state("small"), Some(ModelState::Ready));
}

#[test]
fn a_model_outside_the_group_is_not_given_back() {
    let w = World::new(&[]).unwrap();
    member(&w, "turbo", 3_000);
    member(&w, "small", 1_000);
    w.model("embedder", Residency::Lazy, 1_000, 1);
    w.load("embedder").unwrap();
    w.load("turbo").unwrap();
    w.clock.advance(10 * SECOND);
    w.load("small").unwrap();
    assert_eq!(w.state("embedder"), Some(ModelState::Ready));
    assert_eq!(w.state("turbo"), Some(ModelState::Absent));
}

/// The idle reaper keeps the member the deployment named, and only once it has named one: the most
/// recently used model is not a choice (after a restart, before any job ran the deployment's
/// choice, nothing is kept).
#[test]
fn the_idle_reaper_keeps_only_the_member_the_deployment_named() {
    let w = World::new(&[]).unwrap();
    member(&w, "turbo", 3_000);
    member(&w, "small", 1_000);
    w.model("embedder", Residency::Lazy, 1_000, 1);
    w.load("small").unwrap();
    w.clock.advance(3_600 * SECOND);
    assert_eq!(w.reg.evict_idle(900 * SECOND), [ModelId::new("small")]);
    assert!(w.reg.keep(&ModelId::new("small")));
    w.load("embedder").unwrap();
    w.load("small").unwrap();
    w.clock.advance(3_600 * SECOND);
    assert_eq!(
        w.reg.evict_idle(900 * SECOND),
        vec![ModelId::new("embedder")]
    );
    assert_eq!(w.state("small"), Some(ModelState::Ready));
    // The resident member is still lazy: another model's load takes its room when it needs it.
    w.model("big", Residency::Lazy, 9_500, 1);
    w.load("big").unwrap();
    assert_eq!(w.state("small"), Some(ModelState::Absent));
}

/// Owner ruling 2026-12-21: only the chosen offline model stays resident when idle. A group kept
/// only while used (the live streaming models) and one given back when idle (the Parakeet models)
/// lose their last member to the idle reaper like any lazy model.
#[test]
fn the_idle_reaper_keeps_no_member_of_a_group_that_is_not_the_chosen_model() {
    let w = World::new(&[]).unwrap();
    member_of(&w, "streaming", 2_000, Group::new("live", Keep::WhileUsed));
    member_of(&w, "parakeet", 1_000, Group::new("parakeet", Keep::Idle));
    member(&w, "small", 1_000);
    assert!(w.reg.keep(&ModelId::new("small")));
    w.load("streaming").unwrap();
    w.load("parakeet").unwrap();
    w.load("small").unwrap();
    w.clock.advance(3_600 * SECOND);
    let mut gone = w.reg.evict_idle(900 * SECOND);
    gone.sort();
    assert_eq!(gone, [ModelId::new("parakeet"), ModelId::new("streaming")]);
    assert_eq!(w.state("small"), Some(ModelState::Ready));
}

/// The deployment names its chosen model ([`ot_engine_gpu::ModelRegistry::keep`]): a model a file
/// asked for by name is given back by the idle reaper even when it was used last, and the chosen
/// one is kept.
#[test]
fn the_idle_reaper_keeps_the_chosen_member_and_not_one_a_file_asked_for() {
    let w = World::new(&[]).unwrap();
    member(&w, "turbo", 3_000);
    member(&w, "small", 1_000);
    assert!(w.reg.keep(&ModelId::new("small")));
    assert!(!w.reg.keep(&ModelId::new("not-registered")));
    w.load("small").unwrap();
    w.clock.advance(10 * SECOND);
    w.load("turbo").unwrap();
    assert_eq!(w.state("small"), Some(ModelState::Absent));
    w.clock.advance(3_600 * SECOND);
    assert_eq!(w.reg.evict_idle(900 * SECOND), [ModelId::new("turbo")]);
    w.load("small").unwrap();
    w.clock.advance(3_600 * SECOND);
    assert!(w.reg.evict_idle(900 * SECOND).is_empty());
    assert_eq!(w.state("small"), Some(ModelState::Ready));
}
