//! Real-card checks, pending the wave sweep: ignored in every lane and in CI.
//!
//! The sweep runs them with `--include-ignored` and sets `OT_ENGINE_TEST_GPU_ORDINAL` (the CUDA
//! ordinal in the test process) and, when the runtime remaps devices without a variable,
//! `OT_ENGINE_TEST_GPU_HOST_INDEX`. Selection refuses host card 0 exactly as the engine does,
//! so a mistaken variable fails here instead of touching that card. A missing variable fails
//! the test: a skip is never silent.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_gpu::{
    CudaDevice, DeviceBackend, DeviceSelection, Direction, Download, Governor, GpuIdentity,
    GpuMetricsSink, GpuSample, ModelId, NvmlLib, NvmlSampler, NvmlSource, PinnedPool, Residency,
    StaticLedger, TransferSink, Upload, VisibleDevices, VramBudget,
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
    let selection = DeviceSelection {
        ordinal,
        declared_host_index: env_u32("OT_ENGINE_TEST_GPU_HOST_INDEX")?,
        refuse_host_zero: true,
    };
    let selected = selection
        .resolve(&VisibleDevices::from_env())
        .map_err(|e| e.to_string())?;
    CudaDevice::open(&selected).map_err(|e| e.to_string())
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

    let (free, total) = dev.mem_info().unwrap();
    assert!(free <= total && total / (1024 * 1024) >= identity.total_mb.saturating_sub(1));
    let (least, greatest) = dev.stream_priority_range().unwrap();
    assert!(greatest <= least);

    let budget = VramBudget {
        vram_budget_mb: identity.total_mb,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let ledger: Arc<dyn Governor> = Arc::new(StaticLedger::new(budget, dev.clone()).unwrap());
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
