//! GPU parity of the top-k kernels against `topk_reference` (M1 row E9): ids equal and scores
//! bit-identical for every case.
//!
//! Runs only with `OT_ENGINE_REQUIRE_GPU=1`, and then fails rather than skips without a GPU
//! (the convention cudakit and speakrs use for their GPU tests). Ordinal 0 of the visible set
//! is used, and selection proves it by PCI bus id and UUID: it refuses host card 0 (root
//! CLAUDE.md: GPU 0 is never touched) and any card that is not the one `CUDA_VISIBLE_DEVICES`
//! names in nvidia-smi's numbering. CUDA's default order is `FASTEST_FIRST`, so set
//! `CUDA_DEVICE_ORDER=PCI_BUS_ID`; without it, `CUDA_VISIBLE_DEVICES=1` on the development host
//! is the A6000 at 84:00 and selection refuses. Each test prints the card it ran on. Needs a
//! build with the kernels built:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENGINE_REQUIRE_GPU=1 \
//!     cargo test -p ot-engine-gpu --features kernels --test topk_gpu -- --test-threads=1 \
//!     --nocapture

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use std::sync::Arc;

use cudakit::{DeviceTensor, Options};
use ot_engine_gpu::runtime::{self, OtRuntime};
use ot_engine_gpu::topk::{TopK, TopKShape, topk_reference};
use ot_engine_gpu::{CudaDevice, DeviceSelection, Direction, Download, PinnedPool, TransferSink};

/// The runtime, its card's copy device and a download pool big enough for every case here.
struct Gpu {
    runtime: Arc<OtRuntime>,
    device: Arc<CudaDevice>,
    results: Arc<PinnedPool<CudaDevice, Download>>,
}

fn gpu() -> Option<Gpu> {
    if std::env::var("OT_ENGINE_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_ENGINE_REQUIRE_GPU=1 to run the GPU parity tests");
        return None;
    }
    let selected = DeviceSelection::new(0).resolve_system().unwrap();
    eprintln!("topk_gpu runs on {}", selected.card());
    // `CUDA_VISIBLE_DEVICES` named this card; selection has proved it is that card.
    assert!(selected.host_index().is_some_and(|h| h != 0));
    let runtime = Arc::new(runtime::open(&selected, Options::default()).unwrap());
    let device = Arc::new(CudaDevice::open(&selected).unwrap());
    let results = Arc::new(PinnedPool::new(Arc::clone(&device), 8 * 32 * 8, 1).unwrap());
    Some(Gpu {
        runtime,
        device,
        results,
    })
}

/// Every copy `select` makes must be reported, and only the result's bytes.
#[derive(Default)]
struct Bytes(std::sync::atomic::AtomicU64);

impl TransferSink for Bytes {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        assert_eq!(direction, Direction::Download);
        self.0
            .fetch_add(bytes, std::sync::atomic::Ordering::Relaxed);
    }
}

/// Deterministic values in [-1, 1) with full mantissas (speakrs' test generator).
fn values(len: usize, seed: u64) -> Vec<f32> {
    let mut state = seed
        .wrapping_mul(6_364_136_223_846_793_005)
        .wrapping_add(1_442_695_040_888_963_407);
    (0..len)
        .map(|_| {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            #[expect(
                clippy::cast_precision_loss,
                reason = "24 random bits are exact in f32"
            )]
            let unit = (state >> 40) as f32 / (1_u64 << 24) as f32;
            unit * 2.0 - 1.0
        })
        .collect()
}

async fn assert_parity(gpu: &Gpu, scores: &[f32], q: usize, n: usize, k: usize) {
    let device = DeviceTensor::upload(gpu.runtime.stream(), scores, &[q * n]).unwrap();
    let mut topk = TopK::new(
        &gpu.runtime,
        &gpu.device,
        &gpu.results,
        TopKShape {
            max_q: q,
            max_n: n,
            k,
        },
    )
    .unwrap();
    let sink = Bytes::default();
    let got = topk.select(&device, q, n, &sink).await.unwrap();
    let want = topk_reference(scores, q, n, k).unwrap();
    assert_eq!(got.ids, want.ids, "ids differ at q={q} n={n} k={k}");
    let bits = |v: &[f32]| v.iter().map(|s| s.to_bits()).collect::<Vec<_>>();
    assert_eq!(
        bits(&got.scores),
        bits(&want.scores),
        "scores differ at q={q} n={n} k={k}"
    );
    let reported = sink.0.load(std::sync::atomic::Ordering::Relaxed);
    assert_eq!(reported, (8 * q * k) as u64, "metered bytes at q={q} k={k}");
}

#[tokio::test]
async fn random_rows_match_the_reference_exactly() {
    let Some(gpu) = gpu() else { return };
    for q in [1, 8, 32] {
        for n in [1_000, 10_000, 100_000] {
            for k in [1, 2, 8] {
                let scores = values(q * n, (q * 1_000_003 + n * 31 + k) as u64);
                assert_parity(&gpu, &scores, q, n, k).await;
            }
        }
    }
}

#[tokio::test]
async fn adversarial_rows_match_the_reference_exactly() {
    let Some(gpu) = gpu() else { return };
    let n = 10_000;
    let k = 8;
    let equal = vec![0.5_f32; n];
    let descending: Vec<f32> = values(n, 7)
        .into_iter()
        .enumerate()
        .map(|(i, _)| -(i as f32))
        .collect();
    let mut nan_runs = values(n, 9);
    for (i, v) in nan_runs.iter_mut().enumerate() {
        if (i / 1_000) % 2 == 0 {
            *v = f32::NAN;
        }
    }
    let zeros: Vec<f32> = (0..n)
        .map(|i| if i % 2 == 0 { 0.0 } else { -0.0 })
        .collect();
    let all_nan = vec![f32::NAN; n];
    let mut infinities = values(n, 11);
    infinities[n - 1] = f32::INFINITY;
    infinities[3] = f32::NEG_INFINITY;
    let rows = [equal, descending, nan_runs, zeros, all_nan, infinities];
    let scores: Vec<f32> = rows.concat();
    assert_parity(&gpu, &scores, rows.len(), n, k).await;
    // A row shorter than one chunk and shorter than k.
    assert_parity(&gpu, &[1.0, f32::NAN, 1.0], 1, 3, 8).await;
}
