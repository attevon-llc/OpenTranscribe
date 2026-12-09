//! An adapter frees its memory outside the registry's lock (review plan GS-R R4): a Whisper
//! unload may take up to `UNLOAD_TIMEOUT` (60 s), and every model's completion bookkeeping
//! ([`ot_engine_gpu::WorkGuard`]'s drop) takes the same lock, so an unload under it stalls the
//! whole card.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use common::{FakeModel, MIB, SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::{Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelState, Residency};

/// The unload blocks until the test releases it (at most two seconds).
struct BlockingUnload {
    started: Mutex<Sender<()>>,
    release: Mutex<Receiver<()>>,
}

impl ModelLoader for BlockingUnload {
    fn weights_bytes(&self) -> u64 {
        6_000 * MIB
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(FakeModel))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {
        let _ = self
            .started
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .send(());
        let _ = self
            .release
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .recv_timeout(2 * SECOND);
    }
}

#[test]
fn a_slow_unload_does_not_hold_up_another_model_s_work() {
    let w = World::new(&[]).unwrap();
    let (started_tx, started) = channel();
    let (release, release_rx) = channel();
    w.register(
        "slow",
        Class::Bulk,
        Residency::Lazy,
        Arc::new(BlockingUnload {
            started: Mutex::new(started_tx),
            release: Mutex::new(release_rx),
        }),
    );
    w.model("other", Residency::Lazy, 1_000, 1);
    w.load("slow").unwrap();
    w.load("other").unwrap();
    let work = w.reg.work(&ModelId::new("other")).unwrap();
    w.clock.advance(600 * SECOND);
    let took = std::thread::scope(|s| {
        let reaping = s.spawn(|| w.reg.evict_idle(300 * SECOND));
        started.recv_timeout(5 * SECOND).unwrap();
        let t0 = Instant::now();
        drop(work);
        let took = t0.elapsed();
        release.send(()).unwrap();
        assert_eq!(reaping.join().unwrap(), [ModelId::new("slow")]);
        took
    });
    assert!(
        took < Duration::from_millis(500),
        "a WorkGuard drop waited {took:?} on another model's unload"
    );
    assert_eq!(w.state("slow"), Some(ModelState::Absent));
    assert_eq!(w.state("other"), Some(ModelState::Ready));
}
