//! Real-card checks, pending the wave sweep: ignored in every lane and in CI.
//!
//! The sweep runs them with `--include-ignored` and sets `OT_ENGINE_TEST_GPU_ORDINAL` (the CUDA
//! ordinal in the test process), optionally `OT_ENGINE_TEST_GPU_HOST_INDEX` (the nvidia-smi
//! index the card must be), and on the host `CUDA_DEVICE_ORDER=PCI_BUS_ID` beside any
//! `CUDA_VISIBLE_DEVICES`: CUDA's default order is `FASTEST_FIRST`, not nvidia-smi's.
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENGINE_TEST_GPU_ORDINAL=0 \
//!     cargo test -p ot-engine-gpu --test real_device -- --include-ignored --test-threads=1
//!
//! Selection proves the card by PCI bus id and UUID and refuses every card `OT_FORBIDDEN_GPUS`
//! names (nvidia-smi indices; unset = none, so a host with one card runs these as they are), the
//! way the engine refuses its `gpu.forbidden` cards, so a mistaken variable fails here instead of
//! touching such a card. A missing variable fails the test: a skip is never silent.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_core::gpu_guard::{FORBIDDEN_GPUS_VAR, forbidden_host_cards};
use ot_engine_gpu::{
    CardRef, CudaDevice, DeviceBackend, DeviceSelection, Direction, Download, EvictingGovernor,
    Governor, GpuIdentity, GpuMetricsSink, GpuSample, ModelId, NvmlLib, NvmlSampler, NvmlSource,
    PinnedPool, Residency, SelectedDevice, TransferSink, Upload, VramBudget,
};

const PENDING: &str = "pending wave: needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL)";

fn env_u32(name: &str) -> Result<Option<u32>, String> {
    std::env::var(name)
        .ok()
        .map(|v| v.parse().map_err(|e| format!("{name}={v}: {e}")))
        .transpose()
}

fn open() -> Result<CudaDevice, String> {
    let ordinal = env_u32("OT_ENGINE_TEST_GPU_ORDINAL")?
        .ok_or("set OT_ENGINE_TEST_GPU_ORDINAL to the CUDA ordinal of the test card")?;
    let selected = select(ordinal)?;
    eprintln!("selected ordinal {ordinal}: {}", selected.card());
    CudaDevice::open(&selected).map_err(|e| e.to_string())
}

fn select(ordinal: u32) -> Result<SelectedDevice, String> {
    let selection = DeviceSelection {
        declared: env_u32("OT_ENGINE_TEST_GPU_HOST_INDEX")?.map(CardRef::HostIndex),
        ..DeviceSelection::new(ordinal)
    };
    let forbidden: Vec<CardRef> =
        forbidden_host_cards(std::env::var(FORBIDDEN_GPUS_VAR).ok().as_deref())?
            .into_iter()
            .map(CardRef::HostIndex)
            .collect();
    selection
        .resolve_system_refusing(&forbidden)
        .map_err(|e| e.to_string())
}

/// Selection alone: reads the card's identity from the driver and NVML, creates no context.
/// Run it with `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1` (accepted, the 3080 Ti)
/// and with the order unset (refused on this host: CUDA's ordinal 0 is the A6000 at 84:00).
#[test]
#[ignore = "pending wave: needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL)"]
fn selection_proves_the_card_by_identity() {
    let ordinal = env_u32("OT_ENGINE_TEST_GPU_ORDINAL")
        .and_then(|o| o.ok_or_else(|| PENDING.to_owned()))
        .unwrap();
    match select(ordinal) {
        Ok(selected) => eprintln!("accepted ordinal {ordinal}: {}", selected.card()),
        Err(e) => panic!("refused ordinal {ordinal}: {e}"),
    }
}

#[derive(Default)]
struct Count(Mutex<Vec<(Direction, u64)>>);

impl TransferSink for Count {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push((direction, bytes));
    }
}

impl GpuMetricsSink for Count {
    fn record(&self, _sample: &GpuSample) {}
}

#[tokio::test]
#[ignore = "pending wave: needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL)"]
async fn pinned_round_trip_on_the_card() {
    let dev = Arc::new(open().expect(PENDING));
    let up = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 1 << 20, 2).unwrap();
    let down = PinnedPool::<_, Download>::new(Arc::clone(&dev), 1 << 20, 2).unwrap();
    let meter = Count::default();
    let data: Vec<u8> = (0..1_000_000u32).map(|i| (i % 251) as u8).collect();
    let mut device = dev.alloc(2 << 20).unwrap();

    let mut block = up.acquire().await.unwrap();
    block.fill_from(&data).unwrap();
    let uploaded = block.upload(&mut device, 4096, &meter).unwrap();
    dev.synchronize(&uploaded).unwrap();
    // Refilling waits for the block's previous upload, so this cannot corrupt the first.
    block.fill_from(&[0xAA; 16]).unwrap();
    drop(block);

    let mut block = down.acquire().await.unwrap();
    let landed = block
        .download(&device, 4096..4096 + data.len(), &meter)
        .unwrap();
    dev.synchronize(&landed).unwrap();
    assert_eq!(block.as_slice().unwrap(), data.as_slice());
    assert_eq!(meter.0.lock().unwrap().len(), 2);
}

#[test]
#[ignore = "pending wave: needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL)"]
fn identity_ledger_and_sampler_on_the_card() {
    let dev = Arc::new(open().expect(PENDING));
    let uuid = dev.uuid().unwrap();
    let nvml = NvmlLib::load()
        .unwrap()
        .expect("NVML is present where CUDA is");
    let identity = GpuIdentity::query(Some(&nvml as &dyn NvmlSource), &uuid)
        .unwrap()
        .expect("identity on a GPU host");
    assert_eq!(identity.uuid, uuid);

    // NVML's `total` is the installed memory; the driver and firmware hold `reserved` of it,
    // which `cuMemGetInfo` never reports, so CUDA's total sits between the two.
    // https://docs.nvidia.com/deploy/nvml-api/structnvmlMemory__v2__t.html ;
    // https://docs.nvidia.com/cuda/cuda-driver-api/group__CUDA__MEM.html (cuMemGetInfo)
    let installed = nvml_wrapper::Nvml::init()
        .unwrap()
        .device_by_uuid(uuid.as_str())
        .unwrap()
        .memory_info()
        .unwrap();
    assert_eq!(identity.total_mb, installed.total / (1024 * 1024));
    let (free, total) = dev.mem_info().unwrap();
    let floor = installed.total.saturating_sub(installed.reserved);
    assert!(
        free <= total && total <= installed.total && total + (1 << 20) >= floor,
        "CUDA free {free} total {total}; NVML total {} reserved {}",
        installed.total,
        installed.reserved
    );
    let (least, greatest) = dev.stream_priority_range().unwrap();
    assert!(greatest <= least);

    let budget = VramBudget {
        vram_budget_mb: identity.total_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let ledger: Arc<dyn Governor> = Arc::new(EvictingGovernor::new(budget, dev.clone()).unwrap());
    let _lease = ledger
        .lease_weights(&ModelId::new("probe"), 1 << 20, Residency::Pinned)
        .unwrap();
    let sampler = NvmlSampler::new(
        Arc::new(nvml),
        &identity,
        ledger,
        Arc::new(Count::default()),
        Duration::from_secs(1),
    );
    let sample = sampler.sample_once().unwrap();
    assert!(sample.nvml_used_bytes <= sample.nvml_total_bytes);
    assert_eq!(sample.leased_weights_bytes, 1 << 20);
}
