//! Test support: a real profile as the starting point and a synthetic engine with a known optimum.

use std::collections::BTreeMap;

use ot_engine_config::{EngineConfig, LoadInputs, MapEnv, load};

use super::measure::{CELL_SCHEMA, CellEvaluator, EvalError, LiveP95, Measurement, RunSpec};

/// The shipped `rtx3080ti-12g` profile, loaded by the engine's own loader.
pub(crate) fn base_config() -> EngineConfig {
    let env = MapEnv::new([("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g")]);
    load(&LoadInputs {
        operator_file: None,
        env: &env,
        gpu: None,
    })
    .unwrap()
    .config
}

/// A cost model of the Whisper batcher with a known optimum.
///
/// - Throughput rises with `max_batch` (log), gains a bonus for a 1-5 ms queue delay, and rises
///   with `live_open_max_batch` (batch work gets bigger batches while a live session is open).
/// - The live chunk p95 is `30 + 10 * live_open_max_batch` ms, so the throughput-optimal live-open
///   cap (32) misses the 150 ms bound; the feasible optimum is 12.
/// - The VRAM peak is `5000 + 150 * max_batch` MB.
/// - The two runs of a cell differ by +-0.5 (a spread of 1.0).
#[derive(Debug, Default)]
pub(crate) struct SyntheticEngine {
    /// Runs made.
    pub(crate) calls: u32,
    /// Peak MB added to every run, to push a cell over the headroom line.
    pub(crate) extra_vram_mb: u64,
}

impl CellEvaluator for SyntheticEngine {
    fn measure(&mut self, config: &EngineConfig, run: RunSpec) -> Result<Measurement, EvalError> {
        self.calls += 1;
        let b = &config.models.whisper_large_v3_turbo.batching;
        let max = f64::from(b.max_batch.value().copied().unwrap_or(1));
        let delay = b.max_queue_delay_us.value().copied().unwrap_or(0);
        let live_open = f64::from(b.live_open_max_batch);
        let bonus = if (1_000..=5_000).contains(&delay) {
            10.0
        } else {
            0.0
        };
        let noise = if run.repeat == 0 { 0.5 } else { -0.5 };
        let throughput = 100.0 + 25.0 * max.ln() + bonus + 5.0 * live_open + noise;
        Ok(Measurement {
            schema: CELL_SCHEMA.to_owned(),
            audio_s_per_s: throughput,
            live_sessions: 32,
            live: BTreeMap::from([(
                "live.streaming.chunk_ms".to_owned(),
                LiveP95 {
                    p95_ms: 30.0 + 10.0 * live_open,
                    n: 10_000,
                },
            )]),
            vram_peak_mb: 5_000 + (150.0 * max) as u64 + self.extra_vram_mb,
            oom_events: 0,
            resource_exhausted: 0,
            batch_refusals: 0,
        })
    }
}

/// An evaluator whose throughput and live p95 are plain functions of the configuration.
pub(crate) struct FnEngine {
    /// Throughput of a run.
    pub(crate) throughput: Box<dyn Fn(&EngineConfig) -> f64>,
    /// Chunk p95 of a run, ms.
    pub(crate) chunk_p95_ms: Box<dyn Fn(&EngineConfig) -> f64>,
    /// Runs made.
    pub(crate) calls: u32,
}

impl FnEngine {
    pub(crate) fn new(
        throughput: impl Fn(&EngineConfig) -> f64 + 'static,
        chunk_p95_ms: impl Fn(&EngineConfig) -> f64 + 'static,
    ) -> Self {
        Self {
            throughput: Box::new(throughput),
            chunk_p95_ms: Box::new(chunk_p95_ms),
            calls: 0,
        }
    }
}

impl CellEvaluator for FnEngine {
    fn measure(&mut self, config: &EngineConfig, run: RunSpec) -> Result<Measurement, EvalError> {
        self.calls += 1;
        let noise = if run.repeat == 0 { 0.5 } else { -0.5 };
        Ok(Measurement {
            schema: CELL_SCHEMA.to_owned(),
            audio_s_per_s: (self.throughput)(config) + noise,
            live_sessions: 32,
            live: BTreeMap::from([(
                "live.streaming.chunk_ms".to_owned(),
                LiveP95 {
                    p95_ms: (self.chunk_p95_ms)(config),
                    n: 10_000,
                },
            )]),
            vram_peak_mb: 6_000,
            oom_events: 0,
            resource_exhausted: 0,
            batch_refusals: 0,
        })
    }
}
