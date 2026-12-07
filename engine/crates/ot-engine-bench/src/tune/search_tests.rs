//! The search against synthetic engines whose optimum is known.

use ot_engine_config::EngineConfig;

use super::cell::{CellCache, CellContext};
use super::constraints::Constraints;
use super::measure::CellEvaluator;
use super::outcome::{Fate, Outcome, StopReason};
use super::search::{Settings, TuneError, Tuner};
use super::space::Knob;
use super::testing::{FnEngine, SyntheticEngine, base_config};

const THRESHOLDS: &str = r#"{"schema":"t","metrics":{
    "live.streaming.chunk_ms.p95": {"bound": 150}}}"#;

fn constraints(bound_ms: u64) -> Constraints {
    let text = THRESHOLDS.replace("150", &bound_ms.to_string());
    Constraints::from_thresholds(&text, &["live.streaming.chunk_ms"]).unwrap()
}

fn settings() -> Settings {
    Settings {
        seconds: 10,
        budget: None,
        confirm_top: 3,
        max_passes: 4,
        knobs: Knob::all(),
    }
}

fn tune_in(
    dir: &std::path::Path,
    engine: &mut dyn CellEvaluator,
    constraints: Constraints,
    settings: Settings,
) -> Result<Outcome, TuneError> {
    let ctx = CellContext {
        mix_id: "mix".to_owned(),
        runs: 2,
    };
    Tuner::new(engine, CellCache::new(dir), ctx, constraints, settings).run(&base_config())
}

fn tune(engine: &mut dyn CellEvaluator, constraints: Constraints) -> Result<Outcome, TuneError> {
    let dir = tempfile::tempdir().unwrap();
    tune_in(dir.path(), engine, constraints, settings())
}

fn whisper(c: &EngineConfig) -> &ot_engine_config::BatchingConfig {
    &c.models.whisper_large_v3_turbo.batching
}

#[test]
fn tuner_respects_live_constraint() {
    let outcome = tune(&mut SyntheticEngine::default(), constraints(150)).unwrap();
    let b = whisper(&outcome.best_config);
    // Throughput alone would pick a live-open cap of 32 (it raises throughput and the live p95
    // with it); the 150 ms bound allows 12.
    assert_eq!(b.live_open_max_batch, 12);
    assert_eq!(b.max_batch.value(), Some(&32));
    assert_eq!(b.max_queue_delay_us.value(), Some(&1_000));
    assert!(outcome.best.confirmed.feasible());
    let refused: Vec<_> = outcome
        .trace
        .iter()
        .filter(|r| r.knob == "whisper-large-v3-turbo.live_open_max_batch" && r.setting == "32")
        .collect();
    assert!(
        refused.iter().all(|r| r.fate == Fate::Infeasible) && !refused.is_empty(),
        "the throughput-optimal cap must be tried and refused: {refused:?}"
    );
    assert_eq!(outcome.stop, StopReason::Converged);
}

#[test]
fn tuner_respects_headroom() {
    // 5000 + 150 * max_batch + 4000 MB: a batch of 16 peaks at 11400 MB, above 92% of 11908.
    let mut engine = SyntheticEngine {
        extra_vram_mb: 4_000,
        ..SyntheticEngine::default()
    };
    let outcome = tune(&mut engine, constraints(10_000)).unwrap();
    assert_eq!(whisper(&outcome.best_config).max_batch.value(), Some(&12));
    assert!(outcome.best.confirmed.vram_peak_mb <= 10_955);
    assert!(outcome.trace.iter().any(|r| {
        r.knob.ends_with("whisper-large-v3-turbo.batch_shape")
            && r.fate == Fate::Infeasible
            && r.measured.as_ref().is_some_and(|m| m.vram_peak_mb > 10_955)
    }));
}

#[test]
fn a_gain_inside_twice_the_spread_does_not_move_the_profile() {
    // The runs differ by 1.0, so a candidate must win by more than 2.0.
    let small = |c: &EngineConfig| {
        100.0
            + if whisper(c).max_queue_delay_us.value() == Some(&1_000) {
                1.5
            } else {
                0.0
            }
    };
    let outcome = tune(&mut FnEngine::new(small, |_| 50.0), constraints(150)).unwrap();
    assert!(outcome.trace.iter().all(|r| r.fate != Fate::Adopted));
    assert_eq!(
        whisper(&outcome.best_config).max_queue_delay_us.value(),
        Some(&0)
    );

    let large = |c: &EngineConfig| {
        100.0
            + if whisper(c).max_queue_delay_us.value() == Some(&1_000) {
                3.0
            } else {
                0.0
            }
    };
    let outcome = tune(&mut FnEngine::new(large, |_| 50.0), constraints(150)).unwrap();
    assert_eq!(
        whisper(&outcome.best_config).max_queue_delay_us.value(),
        Some(&1_000)
    );
}

#[test]
fn an_infeasible_start_is_left_for_any_feasible_candidate() {
    // The shipped delay of 0 breaks the bound; any non-zero delay meets it, however slow.
    let slow_when_zero = |c: &EngineConfig| {
        if whisper(c).max_queue_delay_us.value() == Some(&0) {
            200.0
        } else {
            100.0
        }
    };
    let outcome = tune(
        &mut FnEngine::new(|_| 100.0, slow_when_zero),
        constraints(150),
    )
    .unwrap();
    assert!(!outcome.base.feasible());
    assert!(outcome.best.confirmed.feasible());
    assert_ne!(
        whisper(&outcome.best_config).max_queue_delay_us.value(),
        Some(&0)
    );
}

#[test]
fn nothing_feasible_is_an_error_naming_the_violation() {
    let err = tune(&mut FnEngine::new(|_| 100.0, |_| 200.0), constraints(150)).unwrap_err();
    let TuneError::NoFeasible(violations) = err else {
        panic!("expected NoFeasible, got {err}");
    };
    assert!(
        violations[0]
            .to_string()
            .contains("live.streaming.chunk_ms")
    );
}

#[test]
fn resume_skips_finished_cells() {
    let dir = tempfile::tempdir().unwrap();
    let mut first = SyntheticEngine::default();
    let a = tune_in(dir.path(), &mut first, constraints(150), settings()).unwrap();
    assert!(first.calls > 0);
    let mut second = SyntheticEngine::default();
    let b = tune_in(dir.path(), &mut second, constraints(150), settings()).unwrap();
    assert_eq!(second.calls, 0, "every cell came from the cache");
    assert_eq!(a.best.config_sha256, b.best.config_sha256);
    assert!(
        b.trace
            .iter()
            .filter_map(|r| r.measured.as_ref())
            .all(|m| m.cached)
    );
}

#[test]
fn the_budget_ends_the_descent_but_not_the_confirmation() {
    let dir = tempfile::tempdir().unwrap();
    let mut engine = SyntheticEngine::default();
    let limited = Settings {
        budget: Some(std::time::Duration::ZERO),
        ..settings()
    };
    let outcome = tune_in(dir.path(), &mut engine, constraints(150), limited).unwrap();
    assert_eq!(outcome.stop, StopReason::Budget);
    // The start (2 runs) and its confirmation at double length (2 runs).
    assert_eq!(engine.calls, 4);
    assert_eq!(outcome.best_config, base_config());
}

#[test]
fn a_candidate_the_loader_refuses_is_reported_not_run() {
    let outcome = tune(&mut SyntheticEngine::default(), constraints(150)).unwrap();
    // scriptrs refuses a batch below its `min_batch`.
    let skipped: Vec<_> = outcome
        .trace
        .iter()
        .filter(|r| matches!(&r.fate, Fate::Skipped { reason } if reason.contains("min_batch")))
        .collect();
    assert!(!skipped.is_empty());
    assert!(skipped.iter().all(|r| r.measured.is_none()));
}
