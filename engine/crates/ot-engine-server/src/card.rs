//! The process's one card and its one VRAM accounting, shared by every registration.
//!
//! Every model on the card leases from the same [`EvictingGovernor`] (wave-2 plan section 3.2;
//! full-pipeline plan section 6), so diarization, the text encoders and later Whisper see each
//! other's memory: two ledgers over one card would each grant the whole budget. The card is
//! opened on first use, so a deployment that runs nothing on it (a CPU-only profile, an
//! embedder role on the host) never creates a CUDA context. Lazy models load through the one
//! [`ModelRegistry`], which is what evicts them for each other.

use std::sync::{Arc, OnceLock};

use ot_engine_config::{EngineConfig, Resolvable};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_gpu::{
    CudaDevice, EvictingGovernor, ModelRegistry, RegistrySettings, SystemClock, VramBudget,
    VramProbe,
};

use crate::card_rules::CardRules;
use crate::gpu_glue::MetricsSink;

/// The opened card: its device, governor and registry.
#[derive(Debug, Clone)]
pub struct Card {
    /// The device (identity, memory probe).
    pub device: Arc<CudaDevice>,
    /// The one VRAM accounting.
    pub governor: Arc<EvictingGovernor>,
    /// The one model registry over it.
    pub registry: ModelRegistry,
}

/// The card, opened on first use from the configuration (module docs).
pub struct CardLedger {
    config: EngineConfig,
    metrics: Arc<EngineMetrics>,
    card: OnceLock<Result<Card, String>>,
}

impl std::fmt::Debug for CardLedger {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CardLedger").finish_non_exhaustive()
    }
}

fn need<T: Copy>(key: &str, value: &Resolvable<T>) -> Result<T, String> {
    match value {
        Resolvable::Value(v) => Ok(*v),
        Resolvable::Pending(row) => Err(format!(
            "{key} is still pending the measurement row {row}; fill it in the profile"
        )),
    }
}

impl CardLedger {
    /// A ledger of the card `config` selects; nothing is opened yet.
    #[must_use]
    pub fn new(config: &EngineConfig, metrics: &Arc<EngineMetrics>) -> Self {
        Self {
            config: config.clone(),
            metrics: Arc::clone(metrics),
            card: OnceLock::new(),
        }
    }

    /// The card, opened on the first call: the card the process sees as ordinal 0 (host card 0
    /// refused), the budget of `[gpu]`, overruns and loads into the metrics.
    ///
    /// # Errors
    ///
    /// Why the card or its budget cannot be used; every later call returns the same reason.
    pub fn get(&self) -> Result<&Card, String> {
        self.card
            .get_or_init(|| open(&self.config, &self.metrics))
            .as_ref()
            .map_err(Clone::clone)
    }
}

fn open(cfg: &EngineConfig, metrics: &Arc<EngineMetrics>) -> Result<Card, String> {
    let selected = CardRules::from_config(&cfg.gpu)
        .map_err(|e| e.to_string())?
        .resolve_system(0)
        .map_err(|e| format!("the card cannot be selected: {e}"))?;
    let device =
        Arc::new(CudaDevice::open(&selected).map_err(|e| format!("cannot open the card: {e}"))?);
    let budget = VramBudget {
        vram_budget_mb: need("gpu.vram_budget_mb", &cfg.gpu.vram_budget_mb)?,
        headroom_mb: need("gpu.headroom_mb", &cfg.gpu.headroom_mb)?,
        reserved_external_mb: need("gpu.reserved_external_mb", &cfg.gpu.reserved_external_mb)?,
        pcm_arena_mb: cfg.gpu.pcm_arena_mb,
    };
    let probe: Arc<dyn VramProbe> = device.clone();
    let governor = Arc::new(
        EvictingGovernor::new(budget, probe)
            .map_err(|e| format!("the VRAM budget is not usable: {e}"))?
            .with_events(Arc::new(MetricsSink(Arc::clone(metrics)))),
    );
    let registry = ModelRegistry::new(
        Arc::clone(&governor),
        Arc::new(SystemClock),
        RegistrySettings::from_config(cfg),
    );
    Ok(Card {
        device,
        governor,
        registry,
    })
}
