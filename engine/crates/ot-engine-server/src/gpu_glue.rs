//! The GPU host layer's seams (`GpuMetricsSink`, `TransferSink`, `Governor`) bound to
//! the core's metrics, transfer meter and admission. `ot-engine-gpu` codes against its own
//! traits so it does not need the core's types; the binary joins them here.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_config::EngineConfig;
#[cfg(any(test, feature = "voiceprint-device"))]
use ot_engine_core::StageName;
#[cfg(test)]
use ot_engine_core::admission::DeviceCapacity;
#[cfg(any(test, feature = "voiceprint-device"))]
use ot_engine_core::job::JobMeter;
use ot_engine_core::metrics::{EngineMetrics, ModelLabel, ModelLabels, VramKind, VramLabels};
use ot_engine_core::metrics::{
    EvictionReasonLabel, LoadFailureLabel, ModelEvictionLabels, ModelFailureLabels,
};
#[cfg(any(test, feature = "voiceprint-device"))]
use ot_engine_core::transfer::{HostMemory, Transfer, TransferKind, TransferMeter};
use ot_engine_gpu::{
    CudaDevice, EvictReason, EvictingGovernor, FailureReason, Governor, GpuError, GpuIdentity,
    GpuMetricsSink, GpuSample, ModelEvents, ModelId, ModelRegistry, NvmlLib, NvmlSampler,
    NvmlSource, RegistrySettings, SystemClock, VramBudget, VramProbe,
};
#[cfg(any(test, feature = "voiceprint-device"))]
use ot_engine_gpu::{Direction, TransferSink};

use crate::card_rules::CardRules;
use crate::settings::need;

/// The engine's card and its one VRAM governor, shared by every model on the card (speakrs and
/// Whisper lease from the same books).
#[derive(Clone)]
pub struct CardLedger {
    /// The card the process sees as ordinal 0, checked against the card rules.
    pub device: Arc<CudaDevice>,
    /// The governor every model leases from.
    pub governor: Arc<EvictingGovernor>,
    /// The one model registry over that governor: lazy models (the text encoders) load and are
    /// evicted for each other through it (`[registry]`).
    pub registry: ModelRegistry,
    /// The card's `GPU-...` UUID, the key NVML knows it by.
    pub uuid: String,
    /// What opening the CUDA context took on the card (NVML used after minus before; 0 without
    /// NVML): the process's own use beside its memory pool when NVML lists no own PID.
    pub context_bytes: u64,
}

impl std::fmt::Debug for CardLedger {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CardLedger").finish_non_exhaustive()
    }
}

impl CardLedger {
    /// Opens the card and builds its governor from `[gpu]`; overruns and loads go to `metrics`.
    ///
    /// # Errors
    ///
    /// The card rules refuse the card, it cannot be opened, or a budget value is pending or
    /// unusable.
    pub(crate) fn open(cfg: &EngineConfig, metrics: &Arc<EngineMetrics>) -> Result<Self, String> {
        let selected = CardRules::from_config(&cfg.gpu)
            .map_err(|e| e.to_string())?
            .resolve_system(0)
            .map_err(|e| format!("the card cannot be selected: {e}"))?;
        let uuid = selected.card().uuid.clone();
        let nvml = NvmlLib::load().ok().flatten();
        let used = || {
            nvml.as_ref()
                .and_then(|n| n.reading(&uuid, std::process::id()).ok())
                .map_or(0, |r| r.used_bytes)
        };
        let before = used();
        let device = Arc::new(
            CudaDevice::open(&selected).map_err(|e| format!("cannot open the card: {e}"))?,
        );
        let context_bytes = if before == 0 {
            0
        } else {
            used().saturating_sub(before)
        };
        tracing::info!(
            context_mib = context_bytes >> 20,
            "the card's CUDA context is open"
        );
        let budget = VramBudget {
            vram_budget_mb: need("gpu.vram_budget_mb", &cfg.gpu.vram_budget_mb)?,
            headroom_mb: need("gpu.headroom_mb", &cfg.gpu.headroom_mb)?,
            reserved_external_mb: need("gpu.reserved_external_mb", &cfg.gpu.reserved_external_mb)?,
            pcm_arena_mb: cfg.gpu.pcm_arena_mb,
        };
        let probe: Arc<dyn VramProbe> = device.clone();
        let governor = EvictingGovernor::new(budget, probe)
            .map_err(|e| format!("the VRAM budget is not usable: {e}"))?
            .with_events(Arc::new(MetricsSink::new(Arc::clone(metrics), None)));
        // The live reserve is committed before any model loads, as the budget check counts it;
        // the live mount lowers it to the slots it serves.
        governor.set_live_reserve(cfg.live.reserve_mb().saturating_mul(1024 * 1024));
        let governor = Arc::new(governor);
        let registry = ModelRegistry::new(
            Arc::clone(&governor),
            Arc::new(SystemClock),
            RegistrySettings::from_config(cfg),
        );
        register_lease_table(cfg, metrics, &governor, context_bytes);
        Ok(Self {
            device,
            governor,
            registry,
            uuid,
            context_bytes,
        })
    }

    /// The NVML sampler of this card (`observability.nvml_sample_ms`): every sample sets the VRAM
    /// gauges and tells the governor what other processes hold now, so the budget follows the
    /// card's live use (another process starting, or exiting, moves it within one period) rather
    /// than the figure the profile was measured with. `None` without NVML (nothing to sample).
    ///
    /// # Errors
    ///
    /// NVML is present but fails, or does not know the card.
    pub(crate) fn sampler(
        &self,
        cfg: &EngineConfig,
        metrics: &Arc<EngineMetrics>,
    ) -> Result<Option<Arc<NvmlSampler>>, GpuError> {
        let Some(nvml) = NvmlLib::load()? else {
            return Ok(None);
        };
        let governor: Arc<dyn Governor> = self.governor.clone();
        let period = Duration::from_millis(cfg.observability.nvml_sample_ms.max(1));
        let card = SampledCard {
            uuid: &self.uuid,
            context_bytes: self.context_bytes,
        };
        sampler_over(Arc::new(nvml), card, governor, period, metrics)
    }
}

/// Tells `/healthz` where to read the per-model lease table from: this card's governor, the
/// configuration's precisions, the lease watch's gauge and the context measured at open.
fn register_lease_table(
    cfg: &EngineConfig,
    metrics: &Arc<EngineMetrics>,
    governor: &Arc<EvictingGovernor>,
    context_bytes: u64,
) {
    let (cfg, governor) = (cfg.clone(), Arc::clone(governor));
    // The metrics hold the closure, so it holds them weakly: no cycle keeps either alive.
    let weak = Arc::downgrade(metrics);
    metrics.set_lease_source(move || {
        let error = weak.upgrade().map_or(0, |m| {
            m.vram_lease_error_bytes
                .get_or_create(&ModelLabels {
                    model: ModelLabel::SpeakrsCommunity1,
                })
                .get()
        });
        crate::vram_table::rows(&governor.snapshot(), &cfg, error, context_bytes)
    });
}

/// The card a sampler reads: its NVML UUID and what its CUDA context took when it was opened.
#[derive(Debug, Clone, Copy)]
pub(crate) struct SampledCard<'a> {
    /// The card's `GPU-...` UUID.
    pub uuid: &'a str,
    /// [`CardLedger::context_bytes`].
    pub context_bytes: u64,
}

/// The NVML sampler of `card` over `nvml`, feeding `governor` and the metrics every `period`;
/// `None` when NVML is absent.
///
/// # Errors
///
/// NVML fails, or does not know the card.
pub(crate) fn sampler_over(
    nvml: Arc<dyn NvmlSource>,
    card: SampledCard<'_>,
    governor: Arc<dyn Governor>,
    period: Duration,
    metrics: &Arc<EngineMetrics>,
) -> Result<Option<Arc<NvmlSampler>>, GpuError> {
    let Some(identity) = GpuIdentity::query(Some(nvml.as_ref()), card.uuid)? else {
        return Ok(None);
    };
    Ok(Some(Arc::new(
        NvmlSampler::new(
            nvml,
            &identity,
            governor,
            Arc::new(MetricsSink::new(
                Arc::clone(metrics),
                Some((identity.name.clone(), identity.uuid.clone())),
            )),
            period,
        )
        .with_context_bytes(card.context_bytes),
    )))
}

fn gauge_value(bytes: u64) -> i64 {
    i64::try_from(bytes).unwrap_or(i64::MAX)
}

/// NVML samples into `ot_engine_vram_bytes{kind}`, `ot_engine_gpu_utilization_ratio` and
/// `ot_engine_gpu_memory_used_bytes`.
#[derive(Debug, Clone)]
pub(crate) struct MetricsSink {
    metrics: Arc<EngineMetrics>,
    /// The card's name and UUID, published with each sample in the registry record.
    card: Option<(String, String)>,
}

impl MetricsSink {
    /// A sink over `metrics`; `card` is the name and UUID to publish samples under.
    pub(crate) fn new(metrics: Arc<EngineMetrics>, card: Option<(String, String)>) -> Self {
        Self { metrics, card }
    }
}

/// Consecutive failed NVML samples after which the card is published as "not sampled".
const SAMPLE_FAILURES_BEFORE_NOT_SAMPLED: u32 = 3;

impl GpuMetricsSink for MetricsSink {
    fn sample_failed(&self, consecutive: u32) {
        if self.card.is_some() && consecutive == SAMPLE_FAILURES_BEFORE_NOT_SAMPLED {
            crate::state::GPU_CARD.clear();
            tracing::warn!(
                consecutive,
                "NVML sampler failing: the card is no longer published in the fleet record"
            );
        }
    }

    fn record(&self, s: &GpuSample) {
        let m = &self.metrics;
        if let Some((name, uuid)) = &self.card {
            crate::state::GPU_CARD.set(crate::registry_record::GpuCard::from_sample(name, uuid, s));
        }
        for (kind, bytes) in [
            (VramKind::NvmlUsed, s.nvml_used_bytes),
            (VramKind::NvmlTotal, s.nvml_total_bytes),
            (VramKind::LeasedWeights, s.leased_weights_bytes),
            (VramKind::LeasedWorkspace, s.leased_workspace_bytes),
            (VramKind::LeasedIndex, s.leased_index_bytes),
            (VramKind::External, s.external_bytes),
            (VramKind::PoolUsed, s.pool_used_bytes),
            (VramKind::PoolUsedHigh, s.pool_used_high_bytes),
            (VramKind::PoolReserved, s.pool_reserved_bytes),
        ] {
            m.vram_bytes
                .get_or_create(&VramLabels { kind })
                .set(gauge_value(bytes));
        }
        m.gpu_utilization_ratio.set(s.utilization);
        m.gpu_memory_used_bytes.set(gauge_value(s.nvml_used_bytes));
    }
}

/// The `model` label of a governed model; `None` for a model no lane has given a label yet,
/// which is then left out of the metrics rather than recorded under a free string.
fn model_label(model: &ModelId) -> Option<ModelLabels> {
    ModelLabel::from_id(model.as_str()).map(|model| ModelLabels { model })
}

/// Governor and registry events into `ot_engine_vram_overrun_total{model}` and
/// `ot_engine_model_loaded{model}`.
impl ModelEvents for MetricsSink {
    fn vram_overrun(&self, model: &ModelId) {
        if let Some(labels) = model_label(model) {
            self.metrics.vram_overrun.get_or_create(&labels).inc();
        }
    }

    fn model_loaded(&self, model: &ModelId, loaded: bool) {
        self.metrics.model_residency(model.as_str(), loaded);
    }

    fn load_took(&self, model: &ModelId, took: Duration) {
        if let Some(labels) = model_label(model) {
            self.metrics
                .model_load_seconds
                .get_or_create(&labels)
                .observe(took.as_secs_f64());
        }
    }

    fn evicted(&self, model: &ModelId, reason: EvictReason) {
        let reason = match reason {
            EvictReason::Room => EvictionReasonLabel::Room,
            EvictReason::Idle => EvictionReasonLabel::Idle,
            EvictReason::Workspace => EvictionReasonLabel::Workspace,
        };
        if let Some(ModelLabels { model }) = model_label(model) {
            self.metrics
                .model_evictions
                .get_or_create(&ModelEvictionLabels { model, reason })
                .inc();
        }
    }

    fn waited(&self, model: &ModelId, waited: Duration) {
        if let Some(labels) = model_label(model) {
            self.metrics
                .registry_wait_seconds
                .get_or_create(&labels)
                .observe(waited.as_secs_f64());
        }
    }

    fn load_failed(&self, model: &ModelId, reason: FailureReason) {
        let reason = match reason {
            FailureReason::OutOfMemory => LoadFailureLabel::OutOfMemory,
            FailureReason::InsufficientMemory => LoadFailureLabel::InsufficientMemory,
            _ => LoadFailureLabel::LoadFailed,
        };
        if let Some(ModelLabels { model }) = model_label(model) {
            self.metrics
                .model_load_failures
                .get_or_create(&ModelFailureLabels { model, reason })
                .inc();
        }
    }
}

/// Pinned copies of one call site (a job, a kind, a stage) into the transfer meter.
#[cfg(any(test, feature = "voiceprint-device"))]
#[derive(Debug, Clone)]
pub(crate) struct PinnedTransfers {
    /// The engine's meter.
    pub meter: TransferMeter,
    /// The job the copies belong to, if any.
    pub job: Option<Arc<JobMeter>>,
    /// What is copied.
    pub kind: TransferKind,
    /// The stage that copies.
    pub stage: StageName,
}

#[cfg(any(test, feature = "voiceprint-device"))]
impl TransferSink for PinnedTransfers {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        let job = self.job.as_deref();
        match direction {
            Direction::Upload => {
                self.meter.h2d(
                    job,
                    Transfer {
                        kind: self.kind,
                        bytes,
                        mem: HostMemory::Pinned,
                        stage: self.stage,
                    },
                );
            }
            Direction::Download => {
                self.meter.d2h(
                    job,
                    Transfer {
                        kind: self.kind,
                        bytes,
                        mem: HostMemory::Pinned,
                        stage: self.stage,
                    },
                );
            }
        }
    }
}

/// Admission's device-bytes check over the VRAM governor: what leases may still take.
#[cfg(test)]
#[derive(Clone)]
pub(crate) struct GovernorCapacity(pub Arc<dyn Governor>);

#[cfg(test)]
impl std::fmt::Debug for GovernorCapacity {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GovernorCapacity").finish_non_exhaustive()
    }
}

#[cfg(test)]
impl DeviceCapacity for GovernorCapacity {
    fn available_bytes(&self) -> Option<u64> {
        let s = self.0.snapshot();
        Some(s.usable_bytes.saturating_sub(s.leased_bytes()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ot_engine_gpu::{EvictingGovernor, GpuError, ModelId, Residency, VramBudget, VramProbe};

    struct Probe;
    impl VramProbe for Probe {
        fn mem_info(&self) -> Result<(u64, u64), GpuError> {
            Ok((10 << 30, 12 << 30))
        }
    }

    fn a_sample() -> GpuSample {
        GpuSample {
            status: ot_engine_gpu::nvml::NvmlStatus::default(),
            nvml_used_bytes: 1,
            nvml_total_bytes: 2,
            leased_weights_bytes: 0,
            leased_workspace_bytes: 0,
            leased_index_bytes: 0,
            external_bytes: 0,
            pool_used_bytes: 0,
            pool_used_high_bytes: 0,
            pool_reserved_bytes: 0,
            utilization: 0.0,
        }
    }

    #[test]
    fn a_dead_sampler_clears_the_published_card_and_a_sample_restores_it() {
        let metrics = Arc::new(EngineMetrics::default());
        let sink = MetricsSink::new(metrics, Some(("Card".to_owned(), "GPU-x".to_owned())));
        sink.record(&a_sample());
        assert!(crate::state::GPU_CARD.get().is_some());
        for n in 1..SAMPLE_FAILURES_BEFORE_NOT_SAMPLED {
            sink.sample_failed(n);
            assert!(
                crate::state::GPU_CARD.get().is_some(),
                "failure {n} keeps it"
            );
        }
        sink.sample_failed(SAMPLE_FAILURES_BEFORE_NOT_SAMPLED);
        assert_eq!(crate::state::GPU_CARD.get(), None);
        sink.record(&a_sample());
        assert!(crate::state::GPU_CARD.get().is_some());
    }

    #[test]
    fn samples_set_the_vram_gauges() {
        let metrics = Arc::new(EngineMetrics::default());
        MetricsSink::new(Arc::clone(&metrics), None).record(&GpuSample {
            status: ot_engine_gpu::nvml::NvmlStatus::default(),
            nvml_used_bytes: 3000,
            nvml_total_bytes: 12000,
            leased_weights_bytes: 1000,
            leased_workspace_bytes: 500,
            leased_index_bytes: 200,
            external_bytes: 700,
            pool_used_bytes: 100,
            pool_used_high_bytes: 900,
            pool_reserved_bytes: 400,
            utilization: 0.5,
        });
        let text = metrics.render().unwrap();
        assert!(text.contains("ot_engine_vram_bytes{kind=\"nvml_used\"} 3000"));
        assert!(text.contains("ot_engine_vram_bytes{kind=\"external\"} 700"));
        assert!(text.contains("ot_engine_vram_bytes{kind=\"leased_index\"} 200"));
        assert!(text.contains("ot_engine_vram_bytes{kind=\"pool_used_high\"} 900"));
        assert!(text.contains("ot_engine_vram_bytes{kind=\"pool_reserved\"} 400"));
        assert!(text.contains("ot_engine_gpu_utilization_ratio 0.5"));
        assert!(text.contains("ot_engine_gpu_memory_used_bytes 3000"));
    }

    #[test]
    fn model_events_set_the_overrun_counter_and_the_loaded_gauge() {
        let metrics = Arc::new(EngineMetrics::default());
        let sink = MetricsSink::new(Arc::clone(&metrics), None);
        let speakrs = ModelId::new("speakrs-community1");
        sink.vram_overrun(&speakrs);
        sink.model_loaded(&speakrs, true);
        // A model without a label yet is not recorded under a free string.
        sink.vram_overrun(&ModelId::new("not-a-model"));
        let text = metrics.render().unwrap();
        assert!(text.contains("ot_engine_vram_overrun_total{model=\"speakrs-community1\"} 1"));
        assert!(text.contains("ot_engine_model_loaded{model=\"speakrs-community1\"} 1"));
        assert!(!text.contains("not-a-model"));
        sink.model_loaded(&speakrs, false);
        let text = metrics.render().unwrap();
        assert!(text.contains("ot_engine_model_loaded{model=\"speakrs-community1\"} 0"));
    }

    #[test]
    fn pinned_copies_reach_the_metrics_and_the_job() {
        let metrics = Arc::new(EngineMetrics::default());
        let job = Arc::new(JobMeter::default());
        let sink = PinnedTransfers {
            meter: TransferMeter::new(Arc::clone(&metrics)),
            job: Some(Arc::clone(&job)),
            kind: TransferKind::Pcm,
            stage: StageName::Diarization,
        };
        sink.pinned_copy(Direction::Upload, 4096);
        sink.pinned_copy(Direction::Download, 1024);
        let t = job.snapshot().transfer;
        assert_eq!((t.h2d_bytes, t.d2h_bytes, t.pcie_copies), (4096, 1024, 2));
        let text = metrics.render().unwrap();
        assert!(text.contains("ot_engine_h2d_bytes_total{kind=\"pcm\"} 4096"));
        assert!(text.contains(
            "ot_engine_pcie_copies_total{direction=\"h2d\",stage=\"diarization\",memory=\"pinned\"} 1"
        ));
    }

    /// The budget never followed the card because nothing sampled NVML in the server.
    /// The sampler the server starts moves the budget with what other processes hold, and back.
    #[test]
    fn the_sampler_moves_the_budget_with_other_processes_and_back() {
        use ot_engine_gpu::fake::FakeNvml;
        use ot_engine_gpu::nvml::{NvmlDeviceInfo, NvmlReading};
        const MIB: u64 = 1 << 20;
        const UUID: &str = "GPU-0a1b2c3d-0000-1111-2222-333344445555";
        let nvml = Arc::new(FakeNvml::new(vec![NvmlDeviceInfo {
            name: "NVIDIA GeForce RTX 3080 Ti".to_owned(),
            uuid: UUID.to_owned(),
            total_bytes: 12_288 * MIB,
            compute_capability: (8, 6),
        }]));
        let budget = VramBudget {
            vram_budget_mb: 11_908,
            headroom_mb: 928,
            reserved_external_mb: 0,
            pcm_arena_mb: 512,
        };
        let gov = Arc::new(EvictingGovernor::new(budget, Arc::new(Probe)).unwrap());
        let metrics = Arc::new(EngineMetrics::default());
        let sampler = sampler_over(
            Arc::clone(&nvml) as Arc<dyn NvmlSource>,
            SampledCard {
                uuid: UUID,
                context_bytes: 0,
            },
            Arc::clone(&gov) as Arc<dyn Governor>,
            Duration::from_secs(1),
            &metrics,
        )
        .unwrap()
        .unwrap();
        let reading = |used_mb: u64| NvmlReading {
            used_bytes: used_mb * MIB,
            total_bytes: 12_288 * MIB,
            utilization_percent: 0,
            own_bytes: None,
        };
        assert_eq!(gov.effective_budget(), 10_468 * MIB);
        // Another process takes 4 000 MiB of the card: it comes off the budget.
        nvml.set_reading(reading(4_000));
        sampler.sample_once().unwrap();
        assert_eq!(gov.effective_budget(), 6_468 * MIB);
        assert!(
            metrics
                .render()
                .unwrap()
                .contains("ot_engine_vram_bytes{kind=\"external\"} 4194304000")
        );
        // It exits: the budget comes back.
        nvml.set_reading(reading(0));
        sampler.sample_once().unwrap();
        assert_eq!(gov.effective_budget(), 10_468 * MIB);
    }

    /// GPUM, 2026-12-06: `ot_engine_vram_bytes` and `ot_engine_gpu_memory_used_bytes` read 0 in
    /// every run because nothing ran the sampler. The loop `serve` spawns (`NvmlSampler::run`)
    /// moves them on its own, with no caller sampling by hand.
    #[tokio::test]
    async fn the_running_sampler_moves_the_vram_gauges_by_itself() {
        use ot_engine_gpu::fake::FakeNvml;
        use ot_engine_gpu::nvml::{NvmlDeviceInfo, NvmlReading};
        const MIB: u64 = 1 << 20;
        const UUID: &str = "GPU-0a1b2c3d-0000-1111-2222-333344445555";
        let nvml = Arc::new(FakeNvml::new(vec![NvmlDeviceInfo {
            name: "NVIDIA GeForce RTX 3080 Ti".to_owned(),
            uuid: UUID.to_owned(),
            total_bytes: 12_288 * MIB,
            compute_capability: (8, 6),
        }]));
        nvml.set_reading(NvmlReading {
            used_bytes: 5_136 * MIB,
            total_bytes: 12_288 * MIB,
            utilization_percent: 40,
            own_bytes: None,
        });
        let budget = VramBudget {
            vram_budget_mb: 11_908,
            headroom_mb: 928,
            reserved_external_mb: 0,
            pcm_arena_mb: 512,
        };
        let gov = Arc::new(EvictingGovernor::new(budget, Arc::new(Probe)).unwrap());
        let metrics = Arc::new(EngineMetrics::default());
        let sampler = sampler_over(
            nvml as Arc<dyn NvmlSource>,
            SampledCard {
                uuid: UUID,
                context_bytes: 0,
            },
            gov as Arc<dyn Governor>,
            Duration::from_millis(5),
            &metrics,
        )
        .unwrap()
        .unwrap();
        let stop = tokio_util::sync::CancellationToken::new();
        let task = tokio::spawn(sampler.run(stop.clone()));
        let want = format!("ot_engine_gpu_memory_used_bytes {}", 5_136 * MIB);
        let mut text = String::new();
        for _ in 0..1_000 {
            text = metrics.render().unwrap();
            if text.contains(&want) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        stop.cancel();
        task.await.unwrap();
        assert!(text.contains(&want), "{text}");
        assert!(
            text.contains(&format!(
                "ot_engine_vram_bytes{{kind=\"nvml_used\"}} {}",
                5_136 * MIB
            )),
            "{text}"
        );
        assert!(
            text.contains("ot_engine_gpu_utilization_ratio 0.4"),
            "{text}"
        );
    }

    #[test]
    fn a_failed_load_counts_by_model_and_reason() {
        let metrics = Arc::new(EngineMetrics::default());
        let sink = MetricsSink::new(Arc::clone(&metrics), None);
        let embed = ModelId::new("embed-minilm-l6");
        sink.load_failed(&embed, FailureReason::OutOfMemory);
        sink.load_failed(&embed, FailureReason::OutOfMemory);
        sink.load_failed(&ModelId::new("gliner-pii"), FailureReason::LoadFailed);
        let text = metrics.render().unwrap();
        assert!(text.contains(
            "ot_engine_model_load_failures_total{model=\"embed-minilm-l6\",reason=\"out_of_memory\"} 2"
        ), "{text}");
        assert!(text.contains(
            "ot_engine_model_load_failures_total{model=\"gliner-pii\",reason=\"load_failed\"} 1"
        ));
        assert!(text.contains(
            "ot_engine_model_load_failures_total{model=\"embed-minilm-l6\",reason=\"insufficient_memory\"} 0"
        ));
    }

    #[test]
    fn capacity_is_the_unleased_part_of_the_budget() {
        let budget = VramBudget {
            vram_budget_mb: 10_000,
            headroom_mb: 1000,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let ledger: Arc<dyn Governor> =
            Arc::new(EvictingGovernor::new(budget, Arc::new(Probe)).unwrap());
        let cap = GovernorCapacity(Arc::clone(&ledger));
        let before = cap.available_bytes().unwrap();
        let _lease = ledger
            .lease_weights(&ModelId::new("m"), 1 << 20, Residency::Pinned)
            .unwrap();
        assert_eq!(cap.available_bytes().unwrap(), before - (1 << 20));
    }
}
