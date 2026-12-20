//! What the two scripted-runner test binaries share: a runner spawned over the fake backend.

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

use std::sync::Arc;

use ot_engine_core::Readiness;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_diar::fake::{FakeBackend, FakeLog, FakeScript};
use ot_engine_diar::{Runner, RunnerConfig};

/// A runner over `script`, its log, its metrics and the readiness (set ready) its latch comes from.
pub(crate) fn spawn_runner(
    script: FakeScript,
    cfg: RunnerConfig,
) -> (Runner, Arc<FakeLog>, Arc<EngineMetrics>, Readiness) {
    let log = FakeLog::new();
    let metrics = Arc::new(EngineMetrics::default());
    let readiness = Readiness::new();
    readiness.set_ready();
    let runner = Runner::spawn(
        FakeBackend::new(script, Arc::clone(&log)),
        cfg,
        Arc::clone(&metrics),
        readiness.fault_latch(),
        tokio::runtime::Handle::current(),
    )
    .unwrap();
    (runner, log, metrics, readiness)
}
