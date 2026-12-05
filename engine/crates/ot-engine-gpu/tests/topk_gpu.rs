//! GPU parity of the top-k kernels against `topk_reference` (M1 row E9): ids equal and scores
//! bit-identical for every case.
//!
//! Runs only with `OT_ENGINE_REQUIRE_GPU=1`, and then fails rather than skips without a GPU
//! (the convention cudakit and speakrs use for their GPU tests). It refuses to run unless
//! `CUDA_VISIBLE_DEVICES` is set and does not expose GPU 0 (root CLAUDE.md: GPU 0 is never
//! touched); ordinal 0 of the visible set is used. Needs a build with the kernels built:
//!
//!   CUDA_VISIBLE_DEVICES=1 OT_ENGINE_REQUIRE_GPU=1 \
//!     cargo test -p ot-engine-gpu --features kernels --test topk_gpu -- --test-threads=1

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use std::sync::Arc;

use cudakit::{DeviceTensor, Options};
use ot_engine_gpu::runtime::{self, OtRuntime};
use ot_engine_gpu::topk::{TopK, topk_reference};

fn gpu() -> Option<Arc<OtRuntime>> {
    if std::env::var("OT_ENGINE_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_ENGINE_REQUIRE_GPU=1 to run the GPU parity tests");
        return None;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    assert!(
        !visible.is_empty() && visible.split(',').all(|d| d.trim() != "0"),
        "set CUDA_VISIBLE_DEVICES to the test card (never GPU 0), got {visible:?}"
    );
    Some(Arc::new(runtime::open(0, Options::default()).unwrap()))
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

fn assert_parity(runtime: &Arc<OtRuntime>, scores: &[f32], q: usize, n: usize, k: usize) {
    let device = DeviceTensor::upload(runtime.stream(), scores, &[q * n]).unwrap();
    let mut topk = TopK::new(runtime, q, n, k).unwrap();
    let got = topk.select(&device, q, n).unwrap();
    let want = topk_reference(scores, q, n, k).unwrap();
    assert_eq!(got.ids, want.ids, "ids differ at q={q} n={n} k={k}");
    let bits = |v: &[f32]| v.iter().map(|s| s.to_bits()).collect::<Vec<_>>();
    assert_eq!(
        bits(&got.scores),
        bits(&want.scores),
        "scores differ at q={q} n={n} k={k}"
    );
}

#[test]
fn random_rows_match_the_reference_exactly() {
    let Some(runtime) = gpu() else { return };
    for q in [1, 8, 32] {
        for n in [1_000, 10_000, 100_000] {
            for k in [1, 2, 8] {
                let scores = values(q * n, (q * 1_000_003 + n * 31 + k) as u64);
                assert_parity(&runtime, &scores, q, n, k);
            }
        }
    }
}

#[test]
fn adversarial_rows_match_the_reference_exactly() {
    let Some(runtime) = gpu() else { return };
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
    assert_parity(&runtime, &scores, rows.len(), n, k);
    // A row shorter than one chunk and shorter than k.
    assert_parity(&runtime, &[1.0, f32::NAN, 1.0], 1, 3, 8);
}
