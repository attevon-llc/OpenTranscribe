//! A model that can be served at a smaller batch ([`ModelLoader::fit`]) is loaded at the
//! largest batch whose lease fits after eviction, and refused only when its smallest does not
//! (a past failure, 2026-12-08: on an RTX 3080 Ti every on-demand Whisper large job was refused
//! because the slot's lane of eight groups needed 8873 MiB beside 3918 MiB pinned, although a
//! lane of four groups fits).

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::sync::{Arc, Mutex, PoisonError};

use common::{FakeModel, MIB, SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::{
    Clock, Fit, Governor, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelState,
    RegistryError, Residency,
};

/// A model of `base` MiB plus `per_batch` MiB per item of its batch, served at batch 1 to 8;
/// records the lease each load received.
struct SizedLoader {
    base: u64,
    per_batch: u64,
    leased: Arc<Mutex<Vec<u64>>>,
}

impl SizedLoader {
    fn bytes(&self, batch: u64) -> u64 {
        (self.base + self.per_batch * batch) * MIB
    }
}

impl ModelLoader for SizedLoader {
    fn weights_bytes(&self) -> u64 {
        self.bytes(8)
    }

    fn min_weights_bytes(&self) -> u64 {
        self.bytes(1)
    }

    fn fit(&self, room: u64) -> Option<Fit> {
        (1..=8u32).rev().find_map(|b| {
            let bytes = self.bytes(u64::from(b));
            (bytes <= room).then_some(Fit {
                bytes,
                batch: Some(b),
            })
        })
    }

    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load(&self, weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.leased
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(weights.bytes() / MIB);
        Ok(Arc::new(FakeModel))
    }

    fn unload(&self, _model: Arc<dyn LoadedModel>) {}
}

/// The 10 000 MiB world with `pinned` MiB pinned and loaded, and "large": 3 600 MiB plus 650
/// per item (8 800 at batch 8, 5 550 at batch 3, 4 250 at batch 1), lazy.
fn world(pinned: u64) -> (World, Arc<Mutex<Vec<u64>>>) {
    let w = World::new(&[]).unwrap();
    w.model_as("slot", Class::Interactive, Residency::Pinned, (pinned, 1));
    let leased = Arc::new(Mutex::new(Vec::new()));
    let loader = SizedLoader {
        base: 3_600,
        per_batch: 650,
        leased: Arc::clone(&leased),
    };
    w.register(
        "large",
        Class::Interactive,
        Residency::Lazy,
        Arc::new(loader),
    );
    w.reg.load_pinned().unwrap();
    (w, leased)
}

fn leases(leased: &Mutex<Vec<u64>>) -> Vec<u64> {
    leased
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .clone()
}

#[test]
fn a_model_too_big_at_its_largest_batch_loads_at_the_largest_that_fits() {
    // 3 918 MiB pinned leaves 6 082: batch 3 (5 550) fits, batch 4 (6 200) does not.
    let (w, leased) = world(3_918);
    w.reg.admit(&ModelId::new("large")).unwrap();
    w.load("large").unwrap();
    assert_eq!(w.state("large"), Some(ModelState::Ready));
    assert_eq!(leases(&leased), [5_550]);
    assert_eq!(w.gov.snapshot().leased_weights_bytes, (3_918 + 5_550) * MIB);
}

#[test]
fn idle_models_are_evicted_before_the_batch_is_cut() {
    // 3 918 pinned and an idle 2 000 MiB model past its minimum residency: 4 082 free, 6 082
    // once it is evicted.
    let (w, leased) = world(3_918);
    w.model_as("idle", Class::Backfill, Residency::Lazy, (2_000, 1));
    w.load("idle").unwrap();
    w.clock.advance(300 * SECOND);
    w.load("large").unwrap();
    assert_eq!(w.state("idle"), Some(ModelState::Absent));
    assert_eq!(leases(&leased), [5_550]);
}

#[test]
fn a_model_whose_smallest_batch_cannot_fit_is_refused_with_that_size() {
    // 6 500 pinned leaves 3 500, below batch 1's 4 250.
    let (w, leased) = world(6_500);
    let err = w.reg.admit(&ModelId::new("large")).unwrap_err();
    let RegistryError::NoRoom { room, .. } = &err else {
        panic!("expected NoRoom, got {err:?}");
    };
    assert_eq!(
        room.need_bytes,
        4_250 * MIB,
        "the refusal names the smallest size"
    );
    assert!(err.to_string().contains("4250 MiB"), "{err}");
    assert!(w.load("large").is_err());
    assert!(leases(&leased).is_empty());
}

/// REALAPP 23:25:15: medium.en loaded at batch 1 (2 249 of 5 695 MiB) beside a distil-large-v3
/// idle for 8 s that loads in 2 s. Past twice its load time it gives its room to the larger batch.
#[test]
fn an_idle_model_past_its_hold_is_evicted_before_the_batch_is_cut() {
    // 3 918 pinned and an idle 1 500 MiB model: 4 582 free (batch 1), 6 082 once it is evicted.
    let (w, leased) = world(3_918);
    w.model_as("distil", Class::Bulk, Residency::Lazy, (1_500, 2));
    w.load("distil").unwrap();
    w.clock.advance(8 * SECOND);
    w.load("large").unwrap();
    assert_eq!(w.state("distil"), Some(ModelState::Absent));
    assert_eq!(leases(&leased), [5_550]);
}

/// A lease is fixed for the model's whole residency, so a load that would be cut to a smaller
/// batch only because an idle model is inside its hold waits for that hold instead.
#[test]
fn a_load_waits_out_an_idle_model_s_hold_rather_than_run_at_a_smaller_batch() {
    let (w, leased) = world(3_918);
    // Of the waiter's class: a lower class would give way at once.
    w.model_as("distil", Class::Interactive, Residency::Lazy, (1_500, 10));
    w.load("distil").unwrap();
    let since = w.clock.now();
    match w.reg.acquire(&ModelId::new("large"), since) {
        Err(RegistryError::Wait { retry_after, .. }) => assert_eq!(retry_after, 20 * SECOND),
        other => panic!("expected Wait, got {other:?}"),
    }
    assert!(leases(&leased).is_empty());
    w.clock.advance(20 * SECOND);
    w.reg
        .acquire(&ModelId::new("large"), since)
        .map(drop)
        .unwrap();
    assert_eq!(w.state("distil"), Some(ModelState::Absent));
    assert_eq!(leases(&leased), [5_550]);
}

/// A model leased small while another process held memory is loaded again at the larger size
/// once that memory is back and a request finds it idle (review plan GS-R R3); never while it has
/// work.
#[test]
fn a_model_leased_small_grows_back_when_it_is_idle_and_the_room_is_free() {
    let (w, leased) = world(3_918);
    w.gov.observe_external(1_500 * MIB);
    w.load("large").unwrap();
    assert_eq!(leases(&leased), [4_250], "batch 1 beside the other process");
    w.gov.observe_external(0);
    let busy = w.reg.work(&ModelId::new("large")).unwrap();
    w.load("large").unwrap();
    assert_eq!(leases(&leased), [4_250], "never while it has work");
    drop(busy);
    w.load("large").unwrap();
    assert_eq!(leases(&leased), [4_250, 5_550]);
    assert_eq!(w.state("large"), Some(ModelState::Ready));
}
