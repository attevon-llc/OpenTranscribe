//! Swapping the Whisper model at run time, on the CPU: two lazy native Whisper models of the
//! synthetic export on one fake card, as the engine serves its slot's model and an on-demand one.
//! Every Whisper model is one exclusive group of the card's registry, so a job for the other model
//! (the app's model choice changed) makes it the one on the card and gives the idle one back,
//! on a card with room for both and on a card with room for one beside a pinned diarizer, which
//! keeps its place either way.

#![cfg(feature = "native")]

mod native_support;

use std::any::Any;
use std::sync::Arc;
use std::time::Duration;

use native_support::{Res, audio, batcher, descriptor, model, run, windows};
use ot_engine_asr::AsrBackend;
use ot_engine_asr::whisper::native::{
    Budget, DeviceProbe, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
    slot_lease,
};
use ot_engine_core::Class;
use ot_engine_gpu::fake::{FakeProbe, ManualClock};
use ot_engine_gpu::{
    EvictingGovernor, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelRegistry,
    ModelSpec, ModelState, RegistrySettings, Residency, VramBudget,
};

const MIB: u64 = 1024 * 1024;
const TURBO: &str = "whisper-large-v3-turbo";
const SMALL: &str = "whisper-small";
const DIAR_MIB: u64 = 64;

struct Instance;

impl LoadedModel for Instance {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// The diarizer: pinned, it only takes memory.
struct Diarizer;

impl ModelLoader for Diarizer {
    fn weights_bytes(&self) -> u64 {
        DIAR_MIB * MIB
    }
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        Ok(Arc::new(Instance))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {}
}

fn sizes() -> LaneSizes {
    LaneSizes {
        groups: 3,
        width: 2,
        steps_per_check: 8,
        decode_capture: false,
    }
}

struct Card {
    _dir: tempfile::TempDir,
    clock: Arc<ManualClock>,
    reg: ModelRegistry,
    models: Vec<(NativeWhisper, DeviceProbe)>,
}

impl Card {
    /// A card with room for `whispers` resident Whisper models beside the pinned diarizer.
    fn new(whispers: u64) -> Res<Self> {
        let dir = model()?;
        let one = slot_lease(dir.path(), sizes(), false)?
            .largest
            .div_ceil(MIB);
        let budget = VramBudget {
            vram_budget_mb: one * whispers + DIAR_MIB,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let gov = Arc::new(EvictingGovernor::new(
            budget,
            Arc::new(FakeProbe::new(1 << 40, 1 << 40)),
        )?);
        let clock = Arc::new(ManualClock::default());
        let settings = RegistrySettings {
            min_residency: Duration::from_secs(120),
            load_wait: Duration::from_secs(30),
            load_order: Vec::new(),
        };
        let reg = ModelRegistry::new(gov, Arc::clone(&clock) as _, settings);
        reg.register(ModelSpec {
            id: ModelId::new("diar"),
            residency: Residency::Pinned,
            loader: Arc::new(Diarizer),
        })?;
        reg.load_pinned()?;
        let mut models = Vec::new();
        for id in [TURBO, SMALL] {
            let mut d = descriptor()?;
            d.engine_id = id.to_owned();
            let config = NativeConfig {
                dir: dir.path().to_path_buf(),
                device: NativeDevice::Host,
                sizes: sizes(),
                batcher: batcher(256),
                budget: Budget::default(),
                residence: NativeResidence::Registry {
                    registry: reg.clone(),
                    residency: Residency::Lazy,
                    class: Class::Interactive,
                },
            };
            let probe = DeviceProbe::default();
            let whisper = NativeWhisper::start_probed(d, &config, Arc::new(|_| {}), probe.clone())?;
            models.push((whisper, probe));
        }
        Ok(Self {
            _dir: dir,
            clock,
            reg,
            models,
        })
    }

    fn state(&self, id: &str) -> Option<ModelState> {
        self.reg.state(&ModelId::new(id))
    }

    /// One job on model `i` (0 turbo, 1 small); every window comes back.
    fn job(&self, i: usize) -> Res {
        let (pcm, chunks) = audio()?;
        let job = windows(&chunks, 1);
        let n = job.len();
        let out = run(&self.models[i].0, &pcm, job)?;
        assert_eq!(out.len(), n, "every window answered");
        Ok(())
    }

    fn finish(self) -> Res {
        for (whisper, _) in self.models {
            whisper.shutdown(Duration::from_secs(60))?;
        }
        Ok(())
    }
}

#[test]
fn with_room_for_both_the_chosen_model_replaces_the_idle_one() -> Res {
    let card = Card::new(2)?;
    card.job(0)?;
    assert_eq!(card.state(TURBO), Some(ModelState::Ready));
    card.clock.advance(Duration::from_secs(10));
    card.job(1)?;
    // The job ran the deployment's choice: the backend names it to the card it is kept on.
    card.models[1].0.keep();
    assert_eq!(card.state(TURBO), Some(ModelState::Absent));
    assert_eq!(card.state(SMALL), Some(ModelState::Ready));
    assert_eq!(
        card.models[0].1.drops(),
        1,
        "turbo's device copy given back"
    );
    assert_eq!(card.state("diar"), Some(ModelState::Ready));
    // The idle reaper keeps the chosen model on the card.
    card.clock.advance(Duration::from_secs(3_600));
    assert!(card.reg.evict_idle(Duration::from_secs(900)).is_empty());
    assert_eq!(card.state(SMALL), Some(ModelState::Ready));
    card.finish()
}

#[test]
fn with_room_for_one_the_old_model_goes_first_and_the_diarizer_stays() -> Res {
    let card = Card::new(1)?;
    card.job(0)?;
    card.clock.advance(Duration::from_secs(10));
    card.job(1)?;
    assert_eq!(card.state(TURBO), Some(ModelState::Absent));
    assert_eq!(card.state(SMALL), Some(ModelState::Ready));
    card.clock.advance(Duration::from_secs(10));
    // Back to the first model: it loads again, the second gives way, the diarizer never moves.
    card.job(0)?;
    assert_eq!(card.state(TURBO), Some(ModelState::Ready));
    assert_eq!(card.state(SMALL), Some(ModelState::Absent));
    assert_eq!(card.models[0].1.builds(), 2);
    assert_eq!(card.state("diar"), Some(ModelState::Ready));
    card.finish()
}
