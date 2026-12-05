//! NVML identity and sampling on a fake NVML (plan section 10.5, part a).

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_gpu::fake::{FakeNvml, FakeProbe};
use ot_engine_gpu::nvml::{NvmlDeviceInfo, NvmlReading, format_cuda_uuid};
use ot_engine_gpu::{
    EvictingGovernor, Governor, GpuError, GpuIdentity, GpuMetricsSink, GpuSample, ModelId,
    NvmlSampler, NvmlSource, Residency, VramBudget,
};
use tokio_util::sync::CancellationToken;

const MIB: u64 = 1024 * 1024;
const OURS: &str = "GPU-0a1b2c3d-0000-1111-2222-333344445555";
const OTHER: &str = "GPU-ffffffff-0000-1111-2222-333344445555";

fn card(uuid: &str) -> NvmlDeviceInfo {
    NvmlDeviceInfo {
        name: "NVIDIA GeForce RTX 3080 Ti".to_owned(),
        uuid: uuid.to_owned(),
        total_bytes: 12_288 * MIB,
        compute_capability: (8, 6),
    }
}

#[test]
fn cuda_uuid_is_formatted_like_nvml() {
    let bytes = [
        0x0a, 0x1b, 0x2c, 0x3d, 0x00, 0x00, 0x11, 0x11, 0x22, 0x22, 0x33, 0x33, 0x44, 0x44, 0x55,
        0x55,
    ];
    assert_eq!(format_cuda_uuid(bytes), OURS);
}

#[test]
fn identity_matches_by_uuid_and_asks_about_no_other_card() {
    let nvml = FakeNvml::new(vec![card(OTHER), card(OURS)]);
    let id = GpuIdentity::query(Some(&nvml), OURS).unwrap().unwrap();
    assert_eq!(id.uuid, OURS);
    assert_eq!(id.total_mb, 12_288);
    assert_eq!(id.compute_capability, (8, 6));
    assert_eq!(id.driver, "580.00");
    assert_eq!(nvml.asked(), [OURS]);
}

#[test]
fn identity_refuses_an_ambiguous_card() {
    let nvml = FakeNvml::new(vec![
        card(OTHER),
        card("GPU-eeeeeeee-0000-1111-2222-333344445555"),
    ]);
    let err = GpuIdentity::query(Some(&nvml), OURS).unwrap_err();
    match err {
        GpuError::AmbiguousCard { uuid, visible } => {
            assert_eq!(uuid, OURS);
            assert_eq!(visible, 2);
        }
        other => panic!("expected AmbiguousCard, got {other:?}"),
    }
}

#[test]
fn identity_is_none_on_a_cpu_host() {
    assert_eq!(GpuIdentity::query(None, OURS).unwrap(), None);
}

#[derive(Default)]
struct Recorder(Mutex<Vec<GpuSample>>);

impl GpuMetricsSink for Recorder {
    fn record(&self, sample: &GpuSample) {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(*sample);
    }
}

type Built = (NvmlSampler, Arc<EvictingGovernor>);

fn sampler(nvml: Arc<FakeNvml>, sink: Arc<Recorder>) -> Result<Built, Box<dyn std::error::Error>> {
    let identity =
        GpuIdentity::query(Some(nvml.as_ref() as &dyn NvmlSource), OURS)?.ok_or("no identity")?;
    let budget = VramBudget {
        vram_budget_mb: 11_200,
        headroom_mb: 1_000,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let probe = Arc::new(FakeProbe::new(8_000 * MIB, 12_288 * MIB));
    let ledger = Arc::new(EvictingGovernor::new(budget, probe)?);
    let governor: Arc<dyn Governor> = ledger.clone();
    let s = NvmlSampler::new(
        nvml,
        &identity,
        governor,
        sink,
        Duration::from_millis(1_000),
    );
    Ok((s, ledger))
}

fn listed_reading() -> NvmlReading {
    NvmlReading {
        used_bytes: 4_000 * MIB,
        total_bytes: 12_288 * MIB,
        utilization_percent: 37,
        own_bytes: Some(1_600 * MIB),
    }
}

#[test]
fn sample_reports_external_as_used_minus_own() {
    let nvml = Arc::new(FakeNvml::new(vec![card(OURS)]));
    let sink = Arc::new(Recorder::default());
    let (s, ledger) = sampler(Arc::clone(&nvml), Arc::clone(&sink)).unwrap();
    let m = ModelId::new("speakrs-community1");
    let _w = ledger
        .lease_weights(&m, 40 * MIB, Residency::Pinned)
        .unwrap();
    let _ws = ledger.lease_workspace(&m, 1_000 * MIB).unwrap();

    nvml.set_reading(listed_reading());
    let listed = s.sample_once().unwrap();
    assert_eq!(listed.external_bytes, 2_400 * MIB);
    assert_eq!(listed.leased_weights_bytes, 40 * MIB);
    assert_eq!(listed.leased_workspace_bytes, 1_000 * MIB);
    assert_eq!(listed.nvml_used_bytes, 4_000 * MIB);
    assert!((listed.utilization - 0.37).abs() < 1e-9);

    // Not listed (a container): own use falls back to what is leased.
    nvml.set_reading(NvmlReading {
        own_bytes: None,
        ..listed_reading()
    });
    assert_eq!(s.sample_once().unwrap().external_bytes, 2_960 * MIB);
    assert_eq!(sink.0.lock().unwrap().len(), 2);
}

#[tokio::test(start_paused = true)]
async fn sampler_runs_every_period_until_cancelled() {
    let nvml = Arc::new(FakeNvml::new(vec![card(OURS)]));
    nvml.set_reading(NvmlReading {
        used_bytes: MIB,
        total_bytes: 12_288 * MIB,
        utilization_percent: 0,
        own_bytes: None,
    });
    let sink = Arc::new(Recorder::default());
    let (s, _ledger) = sampler(nvml, Arc::clone(&sink)).unwrap();
    let cancel = CancellationToken::new();
    let task = tokio::spawn(Arc::new(s).run(cancel.clone()));
    // The first tick is immediate; then one per second.
    for _ in 0..3 {
        tokio::time::sleep(Duration::from_millis(1_000)).await;
    }
    cancel.cancel();
    task.await.unwrap();
    let n = sink.0.lock().unwrap().len();
    assert!((3..=4).contains(&n), "{n} samples in 3 s at 1 s");
}
