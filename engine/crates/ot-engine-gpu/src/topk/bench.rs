//! Timing of [`super::TopK`] at a grid of shapes (M1 row E9, the G4 match budget).
//!
//! The method is speakrs' tuner's: every shape is set up first, warmed up, then timed in
//! rounds whose order alternates (forward, then reverse) so clock and thermal drift lands on
//! every shape alike, and medians are reported. Each sample is CUDA events around the launch
//! group (both kernels), which is what adds to a GEMM's time in the matcher; the wall time of
//! a whole `select` (launches, the one copy and the wait) is reported beside it.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

use cudakit::DeviceTensor;
use cudakit::cudarc::driver::sys::CUevent_flags;

use super::{TopK, TopKShape, cudakit};
use crate::cuda::driver;
use crate::runtime::OtRuntime;
use crate::{CudaDevice, Direction, Download, GpuError, PinnedPool, TransferSink};

/// The grid and the sample counts.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BenchConfig {
    /// Query rows per call.
    pub qs: Vec<usize>,
    /// Profiles (columns) per row.
    pub ns: Vec<usize>,
    /// Results per row.
    pub ks: Vec<usize>,
    /// Untimed calls per shape before timing.
    pub warmup: usize,
    /// Timed rounds; each round times every shape once.
    pub rounds: usize,
}

/// Percentiles of one shape's samples, in milliseconds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Summary {
    /// Median.
    pub p50_ms: f64,
    /// 95th percentile (nearest rank).
    pub p95_ms: f64,
}

/// One shape's result.
#[derive(Debug, Clone, PartialEq)]
pub struct BenchPoint {
    /// Rows.
    pub q: usize,
    /// Columns.
    pub n: usize,
    /// Results per row.
    pub k: usize,
    /// Both kernels, by CUDA events.
    pub launch: Summary,
    /// A whole `select`, by the host clock.
    pub select: Summary,
    /// Samples behind each summary.
    pub samples: usize,
    /// Device-to-host bytes one `select` reported to its transfer sink.
    pub d2h_bytes_per_select: u64,
}

/// Counts what `select` reports, so the report shows the metered copy size.
#[derive(Debug, Default)]
struct CountingSink {
    d2h: AtomicU64,
}

impl TransferSink for CountingSink {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        if direction == Direction::Download {
            self.d2h.fetch_add(bytes, Ordering::Relaxed);
        }
    }
}

/// Nearest-rank p50 and p95 of `samples` (sorted here); zeros for no samples.
pub(crate) fn summarize(mut samples: Vec<f64>) -> Summary {
    if samples.is_empty() {
        return Summary {
            p50_ms: 0.0,
            p95_ms: 0.0,
        };
    }
    samples.sort_by(f64::total_cmp);
    let rank = |p: f64| {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            clippy::cast_precision_loss,
            reason = "a rank of a short sample list: positive, small and rounded up on purpose"
        )]
        let index = (p * samples.len() as f64).ceil() as usize;
        samples[index.clamp(1, samples.len()) - 1]
    };
    Summary {
        p50_ms: rank(0.50),
        p95_ms: rank(0.95),
    }
}

/// Deterministic scores in [-1, 1) with full mantissas.
fn scores(len: usize, seed: u64) -> Vec<f32> {
    let mut state = seed | 1;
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

struct Shape {
    q: usize,
    n: usize,
    k: usize,
    scores: DeviceTensor<f32>,
    topk: TopK,
    launch: Vec<f64>,
    select: Vec<f64>,
    d2h_bytes: u64,
}

/// Times every shape of `config` on `runtime`, reading results back through a one-block
/// download pool of `device` sized for the largest shape.
///
/// # Errors
///
/// Any [`GpuError`] of setting a shape up, launching or reading back.
pub async fn run(
    runtime: &Arc<OtRuntime>,
    device: &Arc<CudaDevice>,
    config: &BenchConfig,
) -> Result<Vec<BenchPoint>, GpuError> {
    let largest = |list: &[usize]| list.iter().copied().max().unwrap_or(1);
    let block = 8 * largest(&config.qs) * largest(&config.ks);
    let results = Arc::new(PinnedPool::<CudaDevice, Download>::new(
        Arc::clone(device),
        block,
        1,
    )?);
    let mut shapes = Vec::new();
    for &q in &config.qs {
        for &n in &config.ns {
            for &k in &config.ks {
                let host = scores(q * n, (q * 31 + n) as u64);
                let scores = DeviceTensor::upload(runtime.stream(), &host, &[q * n])
                    .map_err(cudakit("DeviceTensor::upload"))?;
                let mut topk = TopK::new(
                    runtime,
                    device,
                    &results,
                    TopKShape {
                        max_q: q,
                        max_n: n,
                        k,
                    },
                )?;
                let sink = CountingSink::default();
                for _ in 0..config.warmup.max(1) {
                    topk.select(&scores, q, n, &sink).await?;
                }
                let d2h_bytes = sink.d2h.load(Ordering::Relaxed) / config.warmup.max(1) as u64;
                shapes.push(Shape {
                    q,
                    n,
                    k,
                    scores,
                    topk,
                    launch: Vec::with_capacity(config.rounds),
                    select: Vec::with_capacity(config.rounds),
                    d2h_bytes,
                });
            }
        }
    }
    let stream = runtime.stream();
    for round in 0..config.rounds {
        let order: Vec<usize> = if round % 2 == 0 {
            (0..shapes.len()).collect()
        } else {
            (0..shapes.len()).rev().collect()
        };
        for index in order {
            let shape = &mut shapes[index];
            let start = stream
                .record_event(Some(CUevent_flags::CU_EVENT_DEFAULT))
                .map_err(driver("cuEventRecord"))?;
            shape.topk.launch(&shape.scores, shape.q, shape.n)?;
            let end = stream
                .record_event(Some(CUevent_flags::CU_EVENT_DEFAULT))
                .map_err(driver("cuEventRecord"))?;
            let elapsed = start
                .elapsed_ms(&end)
                .map_err(driver("cuEventElapsedTime"))?;
            shape.launch.push(f64::from(elapsed));
            let clock = Instant::now();
            shape
                .topk
                .select(&shape.scores, shape.q, shape.n, &CountingSink::default())
                .await?;
            shape.select.push(clock.elapsed().as_secs_f64() * 1e3);
        }
    }
    Ok(shapes
        .into_iter()
        .map(|shape| BenchPoint {
            q: shape.q,
            n: shape.n,
            k: shape.k,
            samples: shape.launch.len(),
            d2h_bytes_per_select: shape.d2h_bytes,
            launch: summarize(shape.launch),
            select: summarize(shape.select),
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::summarize;

    #[test]
    fn nearest_rank_percentiles() {
        let samples: Vec<f64> = (1..=100).map(f64::from).collect();
        let summary = summarize(samples);
        assert!((summary.p50_ms - 50.0).abs() < f64::EPSILON);
        assert!((summary.p95_ms - 95.0).abs() < f64::EPSILON);
        assert!((summarize(vec![3.0]).p95_ms - 3.0).abs() < f64::EPSILON);
        assert!(summarize(Vec::new()).p50_ms.abs() < f64::EPSILON);
    }
}
