//! The registry tests' world: fake loaders on a fake probe and a manual clock, over a
//! 10 000 MiB budget unless a test names another (policy in section 3.2).

use std::any::Any;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_core::Class;
use ot_engine_gpu::fake::{FakeProbe, ManualClock, RecordingEvents};
use ot_engine_gpu::{
    Clock, EvictingGovernor, Lease, LoadError, LoadedModel, ModelId, ModelLoader, ModelRegistry,
    ModelSpec, ModelState, RegistryError, RegistrySettings, Residency, VramBudget, VramError,
};

pub(crate) const MIB: u64 = 1024 * 1024;
pub(crate) const GIB: u64 = 1024 * MIB;
pub(crate) const SECOND: Duration = Duration::from_secs(1);

pub(crate) struct FakeModel;
impl LoadedModel for FakeModel {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// Loads in `load_time` of the manual clock and logs every load and unload.
struct FakeLoader {
    name: &'static str,
    weights_mib: u64,
    workspace_mib_per_item: u64,
    load_time: Duration,
    clock: Arc<ManualClock>,
    log: Arc<Mutex<Vec<String>>>,
}

impl ModelLoader for FakeLoader {
    fn weights_bytes(&self) -> u64 {
        self.weights_mib * MIB
    }
    fn workspace_bytes(&self, class: u32) -> u64 {
        self.workspace_mib_per_item * u64::from(class) * MIB
    }
    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        self.clock.advance(self.load_time);
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(format!("load {}", self.name));
        Ok(Arc::new(FakeModel))
    }
    fn unload(&self, _model: Arc<dyn LoadedModel>) {
        self.log
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(format!("unload {}", self.name));
    }
}

/// A 10 000 MiB budget, a 120 s minimum residency, a 30 s load wait.
pub(crate) struct World {
    pub(crate) clock: Arc<ManualClock>,
    pub(crate) log: Arc<Mutex<Vec<String>>>,
    pub(crate) events: Arc<RecordingEvents>,
    pub(crate) gov: Arc<EvictingGovernor>,
    pub(crate) reg: ModelRegistry,
}

impl World {
    pub(crate) fn new(load_order: &[&str]) -> Result<Self, VramError> {
        Self::with_budget(10_000, load_order)
    }

    /// As [`World::new`] over a budget of `budget_mb`.
    pub(crate) fn with_budget(budget_mb: u64, load_order: &[&str]) -> Result<Self, VramError> {
        let clock = Arc::new(ManualClock::default());
        let events = Arc::new(RecordingEvents::default());
        let budget = VramBudget {
            vram_budget_mb: budget_mb,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let gov = Arc::new(
            EvictingGovernor::new(budget, Arc::new(FakeProbe::new(64 * GIB, 64 * GIB)))?
                .with_events(Arc::clone(&events) as _),
        );
        let settings = RegistrySettings {
            min_residency: 120 * SECOND,
            load_wait: 30 * SECOND,
            load_order: load_order.iter().map(|m| ModelId::new(m)).collect(),
        };
        let reg = ModelRegistry::new(Arc::clone(&gov), Arc::clone(&clock) as _, settings);
        Ok(Self {
            clock,
            log: Arc::default(),
            events,
            gov,
            reg,
        })
    }

    /// Registers `name` with `weights_mib` of weights, 100 MiB of workspace per item.
    pub(crate) fn model(
        &self,
        name: &'static str,
        residency: Residency,
        weights_mib: u64,
        load_s: u64,
    ) {
        self.model_as(name, Class::Bulk, residency, (weights_mib, load_s));
    }

    /// As [`World::model`], serving `class`.
    pub(crate) fn model_as(
        &self,
        name: &'static str,
        class: Class,
        residency: Residency,
        (weights_mib, load_s): (u64, u64),
    ) {
        let loader = FakeLoader {
            name,
            weights_mib,
            workspace_mib_per_item: 100,
            load_time: Duration::from_secs(load_s),
            clock: Arc::clone(&self.clock),
            log: Arc::clone(&self.log),
        };
        self.register(name, class, residency, Arc::new(loader));
    }

    /// Registers `loader` as `name`, serving `class`.
    pub(crate) fn register(
        &self,
        name: &str,
        class: Class,
        residency: Residency,
        loader: Arc<dyn ModelLoader>,
    ) {
        self.reg
            .register_as(
                ModelSpec {
                    id: ModelId::new(name),
                    residency,
                    loader,
                },
                class,
            )
            .unwrap_or_else(|e| unreachable!("{e}"));
    }

    pub(crate) fn load(&self, name: &str) -> Result<(), RegistryError> {
        self.reg
            .acquire(&ModelId::new(name), self.clock.now())
            .map(drop)
    }

    pub(crate) fn state(&self, name: &str) -> Option<ModelState> {
        self.reg.state(&ModelId::new(name))
    }

    pub(crate) fn log(&self) -> Vec<String> {
        self.log.lock().map(|l| l.clone()).unwrap_or_default()
    }
}
