//! Which card this is, and what NVML says about it while the engine runs.
//!
//! NVML is matched to the CUDA device by PCI bus id or UUID and every query names that card,
//! so no other card is ever asked for anything. The library is initialised with no flags, as
//! nvidia-smi does: under `NVML_INIT_FLAG_NO_ATTACH` the lookups by UUID and by PCI bus id
//! return `NOT_FOUND` for every card (measured on driver 620.70 on 2026-12-05), which left the
//! identity check nothing to match. Attaching is NVML's read-only device state, not a CUDA
//! context. [`NvmlSource`] is the seam: [`NvmlLib`] is the real library, the fake in
//! `crate::fake` serves the tests.

use std::sync::Arc;
use std::time::Duration;

use nvml_wrapper::Nvml;
use nvml_wrapper::enum_wrappers::device::TemperatureSensor;
use nvml_wrapper::enums::device::UsedGpuMemory;
use nvml_wrapper::error::NvmlError;
use tokio_util::sync::CancellationToken;

use crate::card::{NvmlCard, PciAddress};
use crate::{Governor, GpuError};

const MIB: u64 = 1024 * 1024;

/// A card as NVML describes it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NvmlDeviceInfo {
    /// Marketing name.
    pub name: String,
    /// `GPU-xxxxxxxx-...`.
    pub uuid: String,
    /// Installed device memory in bytes.
    pub total_bytes: u64,
    /// CUDA compute capability.
    pub compute_capability: (u32, u32),
}

/// One NVML reading of the card.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NvmlReading {
    /// Device memory in use, by anyone.
    pub used_bytes: u64,
    /// Installed device memory.
    pub total_bytes: u64,
    /// Percent of the last sample period a kernel was running.
    pub utilization_percent: u32,
    /// What NVML attributes to this process. `None` when the process is not listed, which is
    /// the normal case inside a container: NVML reports host PIDs.
    pub own_bytes: Option<u64>,
}

/// What a board may or may not report, each `None` when it does not (never a guess).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct NvmlStatus {
    /// The card's index on the host (`nvmlDeviceGetIndex`).
    pub index: Option<u32>,
    /// Percent of the last sample period a kernel was running (`nvmlDeviceGetUtilizationRates`).
    pub utilization_percent: Option<u32>,
    /// GPU temperature in degrees Celsius (`nvmlDeviceGetTemperature`).
    pub temperature_c: Option<u32>,
}

/// The NVML calls the engine makes.
pub trait NvmlSource: Send + Sync {
    /// Devices NVML can see.
    ///
    /// # Errors
    ///
    /// The NVML call failed.
    fn device_count(&self) -> Result<u32, GpuError>;

    /// The driver version string.
    ///
    /// # Errors
    ///
    /// The NVML call failed.
    fn driver_version(&self) -> Result<String, GpuError>;

    /// The card with this UUID, or `None` if no visible card has it.
    ///
    /// # Errors
    ///
    /// The NVML call failed for a reason other than "not found".
    fn device(&self, uuid: &str) -> Result<Option<NvmlDeviceInfo>, GpuError>;

    /// Memory and utilisation of the card with this UUID; `pid` is looked up in its process
    /// list.
    ///
    /// # Errors
    ///
    /// The NVML call failed.
    fn reading(&self, uuid: &str, pid: u32) -> Result<NvmlReading, GpuError>;

    /// The queries a board may not support, for the card with this UUID. A source that has none
    /// of them (the default) reports `None` for each.
    ///
    /// # Errors
    ///
    /// An NVML call failed for a reason other than "not supported".
    fn optional_status(&self, _uuid: &str) -> Result<NvmlStatus, GpuError> {
        Ok(NvmlStatus::default())
    }

    /// The card at this PCI address and its NVML index, or `None` if NVML lists none there.
    /// Only that card is asked about.
    ///
    /// # Errors
    ///
    /// The NVML call failed for a reason other than "not found".
    fn card_by_pci(&self, pci: PciAddress) -> Result<Option<NvmlCard>, GpuError>;
}

/// The card the engine runs on.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GpuIdentity {
    /// Marketing name.
    pub name: String,
    /// `GPU-xxxxxxxx-...`, the key NVML and CUDA share.
    pub uuid: String,
    /// Installed device memory in MiB.
    pub total_mb: u64,
    /// CUDA compute capability.
    pub compute_capability: (u32, u32),
    /// NVIDIA driver version.
    pub driver: String,
}

impl GpuIdentity {
    /// Identify the CUDA device whose UUID is `cuda_uuid` through NVML.
    ///
    /// `None` on a CPU host, which has no NVML.
    ///
    /// # Errors
    ///
    /// [`GpuError::AmbiguousCard`] when no visible NVML device has the UUID: the engine
    /// refuses to start rather than guess a card. Any failing NVML call.
    pub fn query(nvml: Option<&dyn NvmlSource>, cuda_uuid: &str) -> Result<Option<Self>, GpuError> {
        let Some(nvml) = nvml else {
            return Ok(None);
        };
        let Some(info) = nvml.device(cuda_uuid)? else {
            return Err(GpuError::AmbiguousCard {
                uuid: cuda_uuid.to_owned(),
                visible: nvml.device_count()?,
            });
        };
        Ok(Some(Self {
            name: info.name,
            uuid: info.uuid,
            total_mb: info.total_bytes / MIB,
            compute_capability: info.compute_capability,
            driver: nvml.driver_version()?,
        }))
    }
}

/// The CUDA driver's 16-byte device UUID in NVML's `GPU-8-4-4-4-12` form.
pub fn format_cuda_uuid(bytes: [u8; 16]) -> String {
    let hex = base16ct::lower::encode_string(&bytes);
    format!(
        "GPU-{}-{}-{}-{}-{}",
        &hex[0..8],
        &hex[8..12],
        &hex[12..16],
        &hex[16..20],
        &hex[20..32]
    )
}

/// The NVIDIA management library, loaded at run time.
pub struct NvmlLib {
    nvml: Nvml,
}

impl std::fmt::Debug for NvmlLib {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("NvmlLib").finish_non_exhaustive()
    }
}

fn nvml_err(call: &'static str) -> impl FnOnce(NvmlError) -> GpuError {
    move |e| GpuError::Nvml {
        call,
        message: e.to_string(),
    }
}

impl NvmlLib {
    /// Load `libnvidia-ml.so.1` (`nvmlInit_v2`). `None` when the library or the driver is
    /// absent: a CPU host.
    ///
    /// # Errors
    ///
    /// The library is present but failed to initialise.
    pub fn load() -> Result<Option<Self>, GpuError> {
        match Nvml::init() {
            Ok(nvml) => Ok(Some(Self { nvml })),
            Err(
                NvmlError::LibloadingError(_)
                | NvmlError::LibraryNotFound
                | NvmlError::DriverNotLoaded,
            ) => Ok(None),
            Err(e) => Err(nvml_err("nvmlInit_v2")(e)),
        }
    }
}

/// `Some` of a supported answer, `None` when the board does not support the query.
fn supported<T>(result: Result<T, NvmlError>, call: &'static str) -> Result<Option<T>, GpuError> {
    match result {
        Ok(v) => Ok(Some(v)),
        Err(NvmlError::NotSupported) => Ok(None),
        Err(e) => Err(nvml_err(call)(e)),
    }
}

impl NvmlSource for NvmlLib {
    fn device_count(&self) -> Result<u32, GpuError> {
        self.nvml
            .device_count()
            .map_err(nvml_err("nvmlDeviceGetCount"))
    }

    fn driver_version(&self) -> Result<String, GpuError> {
        self.nvml
            .sys_driver_version()
            .map_err(nvml_err("nvmlSystemGetDriverVersion"))
    }

    fn device(&self, uuid: &str) -> Result<Option<NvmlDeviceInfo>, GpuError> {
        let device = match self.nvml.device_by_uuid(uuid) {
            Ok(d) => d,
            Err(NvmlError::NotFound | NvmlError::InvalidArg) => return Ok(None),
            Err(e) => return Err(nvml_err("nvmlDeviceGetHandleByUUID")(e)),
        };
        let cc = device
            .cuda_compute_capability()
            .map_err(nvml_err("nvmlDeviceGetCudaComputeCapability"))?;
        Ok(Some(NvmlDeviceInfo {
            name: device.name().map_err(nvml_err("nvmlDeviceGetName"))?,
            uuid: device.uuid().map_err(nvml_err("nvmlDeviceGetUUID"))?,
            total_bytes: device
                .memory_info()
                .map_err(nvml_err("nvmlDeviceGetMemoryInfo"))?
                .total,
            compute_capability: (
                u32::try_from(cc.major).unwrap_or(0),
                u32::try_from(cc.minor).unwrap_or(0),
            ),
        }))
    }

    fn card_by_pci(&self, pci: PciAddress) -> Result<Option<NvmlCard>, GpuError> {
        let device = match self.nvml.device_by_pci_bus_id(pci.to_string()) {
            Ok(d) => d,
            Err(NvmlError::NotFound | NvmlError::InvalidArg) => return Ok(None),
            Err(e) => return Err(nvml_err("nvmlDeviceGetHandleByPciBusId_v2")(e)),
        };
        let info = device
            .pci_info()
            .map_err(nvml_err("nvmlDeviceGetPciInfo_v3"))?;
        Ok(Some(NvmlCard {
            index: device.index().map_err(nvml_err("nvmlDeviceGetIndex"))?,
            pci: PciAddress {
                domain: info.domain,
                bus: info.bus,
                device: info.device,
            },
            uuid: device.uuid().map_err(nvml_err("nvmlDeviceGetUUID"))?,
            name: device.name().map_err(nvml_err("nvmlDeviceGetName"))?,
        }))
    }

    fn optional_status(&self, uuid: &str) -> Result<NvmlStatus, GpuError> {
        let device = self
            .nvml
            .device_by_uuid(uuid)
            .map_err(nvml_err("nvmlDeviceGetHandleByUUID"))?;
        Ok(NvmlStatus {
            index: supported(device.index(), "nvmlDeviceGetIndex")?,
            utilization_percent: supported(
                device.utilization_rates().map(|u| u.gpu),
                "nvmlDeviceGetUtilizationRates",
            )?,
            temperature_c: supported(
                device.temperature(TemperatureSensor::Gpu),
                "nvmlDeviceGetTemperature",
            )?,
        })
    }

    fn reading(&self, uuid: &str, pid: u32) -> Result<NvmlReading, GpuError> {
        let device = self
            .nvml
            .device_by_uuid(uuid)
            .map_err(nvml_err("nvmlDeviceGetHandleByUUID"))?;
        let memory = device
            .memory_info()
            .map_err(nvml_err("nvmlDeviceGetMemoryInfo"))?;
        let utilization = device
            .utilization_rates()
            .map_err(nvml_err("nvmlDeviceGetUtilizationRates"))?;
        let own_bytes = device
            .running_compute_processes()
            .map_err(nvml_err("nvmlDeviceGetComputeRunningProcesses"))?
            .into_iter()
            .find(|p| p.pid == pid)
            .and_then(|p| match p.used_gpu_memory {
                UsedGpuMemory::Used(bytes) => Some(bytes),
                UsedGpuMemory::Unavailable => None,
            });
        Ok(NvmlReading {
            used_bytes: memory.used,
            total_bytes: memory.total,
            utilization_percent: utilization.gpu,
            own_bytes,
        })
    }
}

/// One sample, in the units of the `ot_engine_vram_bytes{kind}`, `ot_engine_gpu_utilization_ratio`
/// and `ot_engine_gpu_memory_used_bytes` gauges.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GpuSample {
    /// What the board reports beyond memory: index, utilisation, temperature.
    pub status: NvmlStatus,
    /// `kind="nvml_used"`, and `ot_engine_gpu_memory_used_bytes`.
    pub nvml_used_bytes: u64,
    /// `kind="nvml_total"`.
    pub nvml_total_bytes: u64,
    /// `kind="leased_weights"`.
    pub leased_weights_bytes: u64,
    /// `kind="leased_workspace"`.
    pub leased_workspace_bytes: u64,
    /// `kind="leased_index"`.
    pub leased_index_bytes: u64,
    /// `kind="external"`: NVML used minus this process's own use.
    pub external_bytes: u64,
    /// `kind="pool_used"`: the default memory pool's live allocations (0 without a pool).
    pub pool_used_bytes: u64,
    /// `kind="pool_used_high"`: their high-water mark since the process started.
    pub pool_used_high_bytes: u64,
    /// `kind="pool_reserved"`: what the pool holds from the device, used or not.
    pub pool_reserved_bytes: u64,
    /// `ot_engine_gpu_utilization_ratio`, 0.0 to 1.0.
    pub utilization: f64,
}

/// Where samples go. The engine's metrics registry implements it by setting the gauges
/// of the engine's GPU metrics; it is never registered on a CPU host.
pub trait GpuMetricsSink: Send + Sync {
    /// Record one sample.
    fn record(&self, sample: &GpuSample);

    /// A sample failed; `consecutive` failures have happened in a row. The default ignores it.
    fn sample_failed(&self, _consecutive: u32) {}
}

/// Samples NVML and the ledger every `observability.nvml_sample_ms`.
pub struct NvmlSampler {
    nvml: Arc<dyn NvmlSource>,
    uuid: String,
    governor: Arc<dyn Governor>,
    sink: Arc<dyn GpuMetricsSink>,
    period: Duration,
    pid: u32,
    context_bytes: u64,
}

impl std::fmt::Debug for NvmlSampler {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("NvmlSampler")
            .field("uuid", &self.uuid)
            .field("period", &self.period)
            .finish_non_exhaustive()
    }
}

impl NvmlSampler {
    /// A sampler of the card `identity` names.
    pub fn new(
        nvml: Arc<dyn NvmlSource>,
        identity: &GpuIdentity,
        governor: Arc<dyn Governor>,
        sink: Arc<dyn GpuMetricsSink>,
        period: Duration,
    ) -> Self {
        Self {
            nvml,
            uuid: identity.uuid.clone(),
            governor,
            sink,
            period,
            pid: std::process::id(),
            context_bytes: 0,
        }
    }

    /// The same sampler, counting `bytes` (the process's CUDA context, measured when the card
    /// was opened) as its own beside what its memory pool holds.
    #[must_use]
    pub fn with_context_bytes(mut self, bytes: u64) -> Self {
        self.context_bytes = bytes;
        self
    }

    /// Take one sample, record it, and tell the governor what other processes hold (it takes
    /// the part beyond `gpu.reserved_external_mb` off its budget). Blocking: NVML calls go to
    /// the driver.
    ///
    /// When NVML does not list this process (inside a container it reports host PIDs), its
    /// own use is what its default memory pool holds plus its CUDA context
    /// ([`Self::with_context_bytes`]), or what it has leased when that is more (and without a
    /// pool). Counting only the leases made every unleased byte the process held (a model's
    /// overrun, a freed block the pool kept) "external" and took it off the budget again.
    ///
    /// # Errors
    ///
    /// An NVML call failed; nothing is recorded.
    pub fn sample_once(&self) -> Result<GpuSample, GpuError> {
        let reading = self.nvml.reading(&self.uuid, self.pid)?;
        let snapshot = self.governor.snapshot();
        let pool = snapshot.pool.unwrap_or_default();
        let own = reading.own_bytes.unwrap_or_else(|| {
            let held = snapshot
                .pool
                .map_or(0, |p| p.reserved_bytes.saturating_add(self.context_bytes));
            snapshot.leased_bytes().max(held)
        });
        let status = self.nvml.optional_status(&self.uuid).unwrap_or_else(|e| {
            tracing::warn!(error = %e, "NVML optional status not read; reported as unknown");
            NvmlStatus::default()
        });
        let sample = GpuSample {
            status,
            nvml_used_bytes: reading.used_bytes,
            nvml_total_bytes: reading.total_bytes,
            leased_weights_bytes: snapshot.leased_weights_bytes,
            leased_workspace_bytes: snapshot.leased_workspace_bytes,
            leased_index_bytes: snapshot.leased_index_bytes,
            external_bytes: reading.used_bytes.saturating_sub(own),
            pool_used_bytes: pool.used_bytes,
            pool_used_high_bytes: pool.used_high_bytes,
            pool_reserved_bytes: pool.reserved_bytes,
            utilization: f64::from(reading.utilization_percent.min(100)) / 100.0,
        };
        self.governor.observe_external(sample.external_bytes);
        self.sink.record(&sample);
        Ok(sample)
    }

    /// Sample every period until `cancel` fires. Each sample runs on the blocking pool, and a
    /// sample still running when the next tick comes delays it rather than piling up.
    pub async fn run(self: Arc<Self>, cancel: CancellationToken) {
        let mut ticks = tokio::time::interval(self.period);
        ticks.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        let mut failures: u32 = 0;
        loop {
            tokio::select! {
                () = cancel.cancelled() => return,
                _ = ticks.tick() => {}
            }
            let sampler = Arc::clone(&self);
            match tokio::task::spawn_blocking(move || sampler.sample_once()).await {
                Ok(Ok(_)) => failures = 0,
                Ok(Err(e)) => {
                    tracing::warn!(error = %e, "NVML sample failed");
                    failures = failures.saturating_add(1);
                    self.sink.sample_failed(failures);
                }
                Err(e) => {
                    tracing::warn!(error = %e, "NVML sample task failed");
                    failures = failures.saturating_add(1);
                    self.sink.sample_failed(failures);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use super::*;
    use crate::fake::{FakeNvml, FakeProbe};
    use crate::{EvictingGovernor, VramBudget};

    const MIB: u64 = 1024 * 1024;
    const UUID: &str = "GPU-0a1b2c3d-0000-1111-2222-333344445555";

    /// The fake NVML, with the optional queries answered by `status`.
    struct WithStatus {
        inner: FakeNvml,
        status: Result<NvmlStatus, ()>,
    }

    impl NvmlSource for WithStatus {
        fn device_count(&self) -> Result<u32, GpuError> {
            self.inner.device_count()
        }
        fn driver_version(&self) -> Result<String, GpuError> {
            self.inner.driver_version()
        }
        fn device(&self, uuid: &str) -> Result<Option<NvmlDeviceInfo>, GpuError> {
            self.inner.device(uuid)
        }
        fn reading(&self, uuid: &str, pid: u32) -> Result<NvmlReading, GpuError> {
            self.inner.reading(uuid, pid)
        }
        fn card_by_pci(&self, pci: PciAddress) -> Result<Option<NvmlCard>, GpuError> {
            self.inner.card_by_pci(pci)
        }
        fn optional_status(&self, _uuid: &str) -> Result<NvmlStatus, GpuError> {
            self.status.map_err(|()| GpuError::Nvml {
                call: "nvmlDeviceGetTemperature",
                message: "unknown error".to_owned(),
            })
        }
    }

    struct Sink(Mutex<Vec<GpuSample>>);
    impl GpuMetricsSink for Sink {
        fn record(&self, sample: &GpuSample) {
            self.0.lock().unwrap().push(*sample);
        }
    }

    fn sample_with(status: Result<NvmlStatus, ()>) -> GpuSample {
        let inner = FakeNvml::new(vec![NvmlDeviceInfo {
            name: "Test card".to_owned(),
            uuid: UUID.to_owned(),
            total_bytes: 12_288 * MIB,
            compute_capability: (8, 6),
        }]);
        inner.set_reading(NvmlReading {
            used_bytes: 4_000 * MIB,
            total_bytes: 12_288 * MIB,
            utilization_percent: 37,
            own_bytes: None,
        });
        let nvml: Arc<dyn NvmlSource> = Arc::new(WithStatus { inner, status });
        let identity = GpuIdentity::query(Some(nvml.as_ref()), UUID)
            .unwrap()
            .unwrap();
        let budget = VramBudget {
            vram_budget_mb: 11_200,
            headroom_mb: 1_000,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let probe = Arc::new(FakeProbe::new(8_000 * MIB, 12_288 * MIB));
        let governor: Arc<dyn Governor> = Arc::new(EvictingGovernor::new(budget, probe).unwrap());
        let sink = Arc::new(Sink(Mutex::new(Vec::new())));
        NvmlSampler::new(nvml, &identity, governor, sink, Duration::from_secs(1))
            .sample_once()
            .unwrap()
    }

    #[test]
    fn a_board_that_reports_nothing_optional_gives_none() {
        let s = sample_with(Ok(NvmlStatus::default()));
        assert_eq!(s.status.index, None);
        assert_eq!(s.status.utilization_percent, None);
        assert_eq!(s.status.temperature_c, None);
    }

    #[test]
    fn what_the_board_reports_is_carried_and_the_rest_stays_none() {
        let s = sample_with(Ok(NvmlStatus {
            index: Some(2),
            utilization_percent: Some(37),
            temperature_c: None,
        }));
        assert_eq!(s.status.index, Some(2));
        assert_eq!(s.status.utilization_percent, Some(37));
        assert_eq!(s.status.temperature_c, None);
    }

    #[test]
    fn a_failed_optional_query_never_fails_the_sample_or_invents_a_value() {
        let s = sample_with(Err(()));
        assert_eq!(s.status, NvmlStatus::default());
        assert_eq!(s.nvml_used_bytes, 4_000 * MIB);
    }

    #[test]
    fn the_default_source_reports_no_optional_status() {
        let nvml = FakeNvml::new(Vec::new());
        assert_eq!(nvml.optional_status(UUID).unwrap(), NvmlStatus::default());
    }

    #[derive(Default)]
    struct Failures(Mutex<Vec<u32>>);
    impl GpuMetricsSink for Failures {
        fn record(&self, _sample: &GpuSample) {}
        fn sample_failed(&self, consecutive: u32) {
            self.0.lock().unwrap().push(consecutive);
        }
    }

    #[tokio::test]
    async fn the_run_loop_reports_consecutive_failures() {
        let inner = FakeNvml::new(vec![NvmlDeviceInfo {
            name: "Test card".to_owned(),
            uuid: UUID.to_owned(),
            total_bytes: 12_288 * MIB,
            compute_capability: (8, 6),
        }]);
        // No reading set: every sample fails.
        let nvml: Arc<dyn NvmlSource> = Arc::new(inner);
        let identity = GpuIdentity::query(Some(nvml.as_ref()), UUID)
            .unwrap()
            .unwrap();
        let budget = VramBudget {
            vram_budget_mb: 11_200,
            headroom_mb: 1_000,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let probe = Arc::new(FakeProbe::new(8_000 * MIB, 12_288 * MIB));
        let governor: Arc<dyn Governor> = Arc::new(EvictingGovernor::new(budget, probe).unwrap());
        let sink = Arc::new(Failures::default());
        let sampler = Arc::new(NvmlSampler::new(
            nvml,
            &identity,
            governor,
            Arc::clone(&sink) as Arc<dyn GpuMetricsSink>,
            Duration::from_millis(5),
        ));
        let cancel = CancellationToken::new();
        let task = tokio::spawn(Arc::clone(&sampler).run(cancel.clone()));
        tokio::time::sleep(Duration::from_millis(200)).await;
        cancel.cancel();
        task.await.unwrap();
        let seen = sink.0.lock().unwrap().clone();
        assert!(seen.len() >= 3, "{seen:?}");
        assert!(
            seen.iter()
                .copied()
                .eq(1..=u32::try_from(seen.len()).unwrap()),
            "{seen:?}"
        );
    }
}
