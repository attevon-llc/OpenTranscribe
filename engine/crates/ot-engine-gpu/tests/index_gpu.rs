//! The device index (feature `index`) against the host: its candidates hold the exact two best
//! live rows of every query, never a cleared row, and its memory is one governor lease.
//!
//! The GPU tests run only with `OT_ENGINE_REQUIRE_GPU=1`, and then fail rather than skip without
//! a GPU, as `topk_gpu.rs` does (read its header for the card selection rules):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENGINE_REQUIRE_GPU=1 \
//!     cargo test -p ot-engine-gpu --features index --test index_gpu -- --test-threads=1 \
//!     --nocapture

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

use std::sync::Arc;

use cudakit::Options;
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::index::{DeviceIndex, IndexCard, IndexShape, Q_BUCKETS};
use ot_engine_gpu::runtime;
use ot_engine_gpu::topk::{PAD_ID, TopKShape};
use ot_engine_gpu::{
    CudaDevice, DeviceSelection, Direction, EvictingGovernor, Governor, ModelId, TransferSink,
    VramBudget,
};

const DIM: usize = 256;
const K: usize = 8;

fn gpu() -> Option<IndexCard> {
    if std::env::var("OT_ENGINE_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_ENGINE_REQUIRE_GPU=1 to run the GPU index tests");
        return None;
    }
    let selected = DeviceSelection::new(0).resolve_system().unwrap();
    eprintln!("index_gpu runs on {}", selected.card());
    assert!(selected.host_index().is_some_and(|h| h != 0));
    Some(IndexCard {
        runtime: Arc::new(runtime::open(&selected, Options::default()).unwrap()),
        device: Arc::new(CudaDevice::open(&selected).unwrap()),
        sink: Arc::new(NoMeter),
    })
}

struct NoMeter;

impl TransferSink for NoMeter {
    fn pinned_copy(&self, direction: Direction, _bytes: u64) {
        assert_eq!(direction, Direction::Download);
    }
}

fn governor() -> EvictingGovernor {
    let budget = VramBudget {
        vram_budget_mb: 8_000,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    EvictingGovernor::new(budget, Arc::new(FakeProbe::new(1 << 40, 1 << 40))).unwrap()
}

/// `count` unit vectors (xorshift64 values, normalised).
fn units(count: usize, seed: u64) -> Vec<f32> {
    let mut x = seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) ^ 0xD1B5_4A32_D192_ED03;
    let mut out = Vec::with_capacity(count * DIM);
    for _ in 0..count {
        let row: Vec<f32> = (0..DIM)
            .map(|_| {
                x ^= x << 13;
                x ^= x >> 7;
                x ^= x << 17;
                #[expect(
                    clippy::cast_precision_loss,
                    reason = "24 random bits are exact in f32"
                )]
                let v = (x >> 40) as f32 / (1_u64 << 24) as f32 - 0.5;
                v
            })
            .collect();
        let norm = row.iter().map(|v| v * v).sum::<f32>().sqrt();
        out.extend(row.iter().map(|v| v / norm));
    }
    out
}

/// The two best live rows of `query`, by exact f32 cosine; a tie to the lower row.
fn exact_top2(rows: &[f32], live: &[bool], query: &[f32]) -> [usize; 2] {
    let mut scored: Vec<(f32, usize)> = rows
        .chunks_exact(DIM)
        .enumerate()
        .filter(|&(i, _)| live[i])
        .map(|(i, r)| (r.iter().zip(query).map(|(a, b)| a * b).sum(), i))
        .collect();
    scored.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
    [scored[0].1, scored[1].1]
}

#[test]
fn the_lease_is_the_whole_shape_and_the_shape_counts_every_buffer() {
    let shape = IndexShape {
        capacity: 4096,
        dim: DIM,
        k: K,
    };
    let rows: usize = Q_BUCKETS.iter().sum();
    let topk = TopKShape {
        max_q: *Q_BUCKETS.last().unwrap(),
        max_n: 4096,
        k: K,
    };
    let want = 4096 * DIM * 2 + rows * (DIM * 2 + 4096 * 4);
    assert_eq!(shape.device_bytes(), want as u64 + topk.device_bytes());
    // Two chunks of 2048 scores, k keys of 8 bytes each per chunk and query, and the pairs.
    assert_eq!(topk.device_bytes(), (64 * 2 * K * 8 + 64 * K * 8) as u64);
}

#[test]
fn candidates_hold_the_exact_two_best_and_never_a_cleared_row() {
    let Some(gpu) = gpu() else { return };
    for n in [1_000_usize, 10_000, 100_000] {
        let gov = governor();
        let capacity = n.next_power_of_two();
        let shape = IndexShape {
            capacity,
            dim: DIM,
            k: K,
        };
        let mut index =
            DeviceIndex::new(&gpu, &gov, &ModelId::new("voiceprint-index"), shape).unwrap();
        assert_eq!(gov.snapshot().leased_index_bytes, shape.device_bytes());
        let mut rows = units(n, n as u64);
        let live: Vec<bool> = (0..n).map(|i| i % 7 != 3).collect();
        for (i, row) in rows.chunks_exact_mut(DIM).enumerate() {
            if !live[i] {
                row.fill(f32::NAN);
            }
        }
        index.write(0, &rows).unwrap();
        // Each query is a cleared row's own vector (it must not come back), a live row's own
        // vector, or a fresh one; 70 queries cross the largest bucket.
        let mut queries = units(n, n as u64)[..35 * DIM].to_vec();
        queries.extend(units(35, 7 + n as u64));
        let found = index.candidates(&queries).unwrap();
        assert_eq!(found.len(), 70 * K);
        let clean: Vec<f32> = rows
            .iter()
            .map(|v| if v.is_nan() { 0.0 } else { *v })
            .collect();
        for (q, got) in queries.chunks_exact(DIM).zip(found.chunks_exact(K)) {
            for &id in got {
                assert!(
                    id == PAD_ID || live[id as usize],
                    "cleared row {id} at n={n}"
                );
            }
            for want in exact_top2(&clean, &live, q) {
                assert!(got.contains(&(want as u32)), "row {want} missing at n={n}");
            }
        }
        drop(index);
        assert_eq!(gov.snapshot().leased_index_bytes, 0);
    }
}

#[test]
fn a_row_written_after_open_is_seen_by_the_next_lookup() {
    let Some(gpu) = gpu() else { return };
    let gov = governor();
    let mut index = DeviceIndex::new(
        &gpu,
        &gov,
        &ModelId::new("voiceprint-index"),
        IndexShape {
            capacity: 1024,
            dim: DIM,
            k: K,
        },
    )
    .unwrap();
    let rows = units(3, 11);
    let found = index.candidates(&rows[..DIM]).unwrap();
    assert!(found.iter().all(|&id| id == PAD_ID), "an empty copy");
    index.write(500, &rows).unwrap();
    let found = index.candidates(&rows[DIM..2 * DIM]).unwrap();
    assert_eq!(found[0], 501);
    index.write(501, &[f32::NAN; DIM]).unwrap();
    let found = index.candidates(&rows[DIM..2 * DIM]).unwrap();
    assert!(!found.contains(&501));
    assert!(index.write(1023, &rows).is_err(), "past the capacity");
}
