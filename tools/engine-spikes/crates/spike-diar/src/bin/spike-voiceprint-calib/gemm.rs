//! GEMM-based top-2 lookup micro-benchmark through cudakit's cuBLASLt `MatmulPlan`
//! (cudakit guide, section 5): scores = queries . profiles^T with FP16 operands and FP32
//! output, then the best two profiles per query.
//!
//! cudakit ships no reduction kernel, so the top-2 runs on the host over the downloaded score
//! matrix; the result reports both the GEMM alone and the whole lookup (GEMM, device-to-host
//! copy, host top-2), because the copy is part of what a real lookup pays.

use std::time::Instant;

use cudakit::{
    DeviceTensor, ExtraSymbols, Gpu, Library, LibraryPolicy, Matmul, Operands, Profile, PtxTier,
    Scale, TierSet,
};

use half::f16;
use rand::SeedableRng;
use rand_chacha::ChaCha8Rng;
use rand_distr::{Distribution, StandardNormal};
use serde::Serialize;
use spike_common::stats::{Summary, l2_normalise};
use spike_common::{Result, SpikeError};
use spike_diar::calib::top2_per_row;

/// Embedding width of the speaker model.
pub(crate) const DIM: usize = 256;

/// cudakit policy for this spike: no embedded kernels, cuBLASLt allowed.
static PROFILE: Profile = Profile {
    consumer: "spike-voiceprint-calib",
    compiled: TierSet::of(&[PtxTier::Sm75]),
    shipped: TierSet::of(&[PtxTier::Sm75]),
    tier_features: &[(PtxTier::Sm75, "cuda-sm75")],
    libraries: LibraryPolicy::Allowed,
    extra_symbols: ExtraSymbols::NONE,
};

/// `count` deterministic L2-normalised `DIM`-d vectors from a seeded ChaCha8 generator.
#[must_use]
pub(crate) fn synthetic_unit_vectors(count: usize, seed: u64) -> Vec<f32> {
    let mut rng = ChaCha8Rng::seed_from_u64(seed);
    let mut out = Vec::with_capacity(count * DIM);
    for _ in 0..count {
        let mut vector: Vec<f32> = (0..DIM).map(|_| StandardNormal.sample(&mut rng)).collect();
        l2_normalise(&mut vector);
        out.extend(vector);
    }
    out
}

fn to_f16_bits(values: &[f32]) -> Vec<u16> {
    values.iter().map(|v| f16::from_f32(*v).to_bits()).collect()
}

/// Latency of one `(profiles, queries)` cell.
#[derive(Debug, Serialize)]
pub(crate) struct GemmRow {
    /// Indexed profiles.
    pub profiles: usize,
    /// Queries per lookup.
    pub queries: usize,
    /// GEMM only, milliseconds (host timer around the launch and a stream sync).
    pub gemm_ms: Option<Summary>,
    /// GEMM, device-to-host copy and host top-2, milliseconds.
    pub lookup_ms: Option<Summary>,
}

/// The device the benchmark runs on: opened once, plans cached per cell.
pub(crate) struct GemmBench {
    gpu: Gpu,
}

impl GemmBench {
    /// Open the target card (ordinal 0 under `CUDA_VISIBLE_DEVICES`) and load cuBLASLt.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Engine`] when the card or cuBLASLt is unavailable.
    pub(crate) fn open() -> Result<Self> {
        let gpu = Gpu::open(0, &PROFILE, None).map_err(|e| SpikeError::engine("open GPU", e))?;
        gpu.prepare(Library::CublasLt)
            .map_err(|e| SpikeError::engine("load cuBLASLt", e))?;
        Ok(Self { gpu })
    }

    /// Time `iterations` lookups (after 10 warm-ups) for one cell.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Engine`] on any CUDA or cuBLASLt failure.
    pub(crate) fn run(
        &self,
        profiles: usize,
        queries: usize,
        iterations: usize,
    ) -> Result<GemmRow> {
        let engine = |what: &'static str| move |e| SpikeError::engine(what, e);
        let stream = self.gpu.stream();
        let index = to_f16_bits(&synthetic_unit_vectors(profiles, 1));
        let batch = to_f16_bits(&synthetic_unit_vectors(queries, 2));
        let profile_tensor = DeviceTensor::upload(stream, &index, &[profiles, DIM])
            .map_err(engine("upload index"))?;
        let query_tensor = DeviceTensor::upload(stream, &batch, &[queries, DIM])
            .map_err(engine("upload queries"))?;
        let mut scores = DeviceTensor::<f32>::zeros(stream, &[queries, profiles])
            .map_err(engine("alloc scores"))?;
        let plan = self
            .gpu
            .matmul_plan(Matmul::linear(queries, profiles, DIM, Operands::F16))
            .map_err(engine("plan"))?;

        let mut gemm_ms = Vec::with_capacity(iterations);
        let mut lookup_ms = Vec::with_capacity(iterations);
        for step in 0..iterations + 10 {
            let started = Instant::now();
            self.gpu
                .matmul(
                    &plan,
                    Scale::OVERWRITE,
                    query_tensor.data(),
                    profile_tensor.data(),
                    scores.data_mut(),
                )
                .map_err(engine("matmul"))?;
            self.gpu.synchronize().map_err(engine("synchronize"))?;
            let gemm = started.elapsed();
            let host = scores.download(stream).map_err(engine("download"))?;
            let top = top2_per_row(&host, queries, profiles);
            let lookup = started.elapsed();
            if step >= 10 && top.len() == queries {
                gemm_ms.push(gemm.as_secs_f64() * 1e3);
                lookup_ms.push(lookup.as_secs_f64() * 1e3);
            }
        }
        Ok(GemmRow {
            profiles,
            queries,
            gemm_ms: Summary::of(&gemm_ms),
            lookup_ms: Summary::of(&lookup_ms),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn synthetic_vectors_are_deterministic_and_unit_length() {
        let a = synthetic_unit_vectors(3, 7);
        assert_eq!(a, synthetic_unit_vectors(3, 7));
        assert_ne!(a, synthetic_unit_vectors(3, 8));
        for row in a.chunks(DIM) {
            let norm: f32 = row.iter().map(|v| v * v).sum::<f32>().sqrt();
            assert!((norm - 1.0).abs() < 1e-5);
        }
    }
}
