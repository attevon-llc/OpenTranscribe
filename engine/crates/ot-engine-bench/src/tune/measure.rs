//! What one run of one candidate configuration reports, and the contract of whatever produces it.
//!
//! The tuner never drives an engine itself. A `CellEvaluator` runs one candidate under the load
//! mix and returns a [`Measurement`] (`ot-tune-cell/v1`): the tuner only searches and judges.
//! The tests plug in a synthetic cost model; the sweeps plug in `super::process::ProcessEvaluator`.

use std::collections::BTreeMap;

use ot_engine_config::EngineConfig;
use serde::{Deserialize, Serialize};

/// `schema` of a measurement file.
pub(crate) const CELL_SCHEMA: &str = "ot-tune-cell/v1";

/// A server-side p95 and how many observations it rests on.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveP95 {
    /// The 95th percentile, milliseconds.
    pub p95_ms: f64,
    /// Observations in the histogram delta over the run; 0 means the row was never measured.
    pub n: u64,
}

/// One run of one candidate, from the engine's own histograms and NVML.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Measurement {
    /// `CELL_SCHEMA`.
    pub schema: String,
    /// Aggregate batch throughput over the run: audio seconds transcribed per wall second. The
    /// tuner's objective.
    pub audio_s_per_s: f64,
    /// Live sessions the mix kept open; 0 for a batch-only mix.
    pub live_sessions: u32,
    /// Server-side live p95 by gate key (`live.streaming.chunk_ms`, as in
    /// `docs/results/benchmark-corpus/parity_thresholds.json` without the `.p95` suffix).
    pub live: BTreeMap<String, LiveP95>,
    /// Highest NVML `memory.used` of the card during the run, MB.
    pub vram_peak_mb: u64,
    /// Out-of-memory events the engine logged during the run.
    pub oom_events: u64,
    /// `RESOURCE_EXHAUSTED` answers the engine gave at the advertised capacity, live and batch.
    pub resource_exhausted: u64,
    /// Of those, the ones batch jobs got (admission refusals, jobs the load generator saw
    /// refused). A capacity search reports them; only live refusals break a live count.
    #[serde(default)]
    pub batch_refusals: u64,
}

/// Why a measurement cannot be used.
#[derive(Debug, thiserror::Error)]
pub enum MeasurementError {
    /// The text is not an `ot-tune-cell/v1` document.
    #[error("not an ot-tune-cell/v1 measurement: {0}")]
    Parse(#[from] serde_json::Error),
    /// The `schema` field names another format.
    #[error("schema is `{0}`, expected `{CELL_SCHEMA}`")]
    Schema(String),
    /// A number that cannot be compared.
    #[error("{field} is {value}; a measurement holds finite, non-negative numbers")]
    Number {
        /// The field.
        field: String,
        /// The offending value.
        value: f64,
    },
}

impl Measurement {
    /// Parse and check a measurement document.
    ///
    /// # Errors
    ///
    /// [`MeasurementError`] for malformed JSON, another schema, or a NaN, infinite or negative
    /// number (which would silently win or lose every comparison).
    pub fn from_json(text: &str) -> Result<Self, MeasurementError> {
        let m: Self = serde_json::from_str(text)?;
        if m.schema != CELL_SCHEMA {
            return Err(MeasurementError::Schema(m.schema));
        }
        let numbers = std::iter::once(("audio_s_per_s".to_owned(), m.audio_s_per_s)).chain(
            m.live
                .iter()
                .map(|(k, v)| (format!("live.{k}.p95_ms"), v.p95_ms)),
        );
        for (field, value) in numbers {
            if !value.is_finite() || value < 0.0 {
                return Err(MeasurementError::Number { field, value });
            }
        }
        Ok(m)
    }
}

/// Which run of a cell this is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct RunSpec {
    /// Length of the run, seconds.
    pub seconds: u64,
    /// 0 for the first run of the cell, 1 for the second.
    pub repeat: u32,
}

/// Why an evaluator could not produce a measurement. The tuner stops: a missing measurement is
/// a broken harness, never an infeasible candidate.
#[derive(Debug, thiserror::Error)]
pub(crate) enum EvalError {
    /// The cell runner could not be started or its files could not be written or read.
    #[error("cell runner I/O: {0}")]
    Io(#[from] std::io::Error),
    /// The cell runner exited with a failure.
    #[error("cell runner failed ({status}); log in {log}")]
    Runner {
        /// Exit status as text.
        status: String,
        /// The runner's captured output.
        log: String,
    },
    /// The runner outlived its limit and was asked to stop with SIGTERM.
    #[error("cell runner passed its {limit_s} s limit and was sent SIGTERM; log in {log}")]
    Timeout {
        /// The limit, seconds.
        limit_s: u64,
        /// The runner's captured output.
        log: String,
    },
    /// The runner's output is not a usable measurement.
    #[error("cell runner output: {0}")]
    Measurement(#[from] MeasurementError),
}

/// Runs one candidate under the load mix.
pub(crate) trait CellEvaluator {
    /// Measure `config` for one run.
    ///
    /// # Errors
    ///
    /// [`EvalError`] when no measurement could be made.
    fn measure(&mut self, config: &EngineConfig, run: RunSpec) -> Result<Measurement, EvalError>;
}

#[cfg(test)]
mod tests {
    use super::*;

    fn doc(throughput: &str, schema: &str) -> String {
        format!(
            r#"{{"schema":"{schema}","audio_s_per_s":{throughput},"live_sessions":32,
            "live":{{"live.streaming.chunk_ms":{{"p95_ms":120.5,"n":9000}}}},
            "vram_peak_mb":9000,"oom_events":0,"resource_exhausted":0}}"#
        )
    }

    #[test]
    fn a_well_formed_measurement_parses() {
        let m = Measurement::from_json(&doc("310.5", CELL_SCHEMA)).unwrap();
        assert!((m.audio_s_per_s - 310.5).abs() < f64::EPSILON);
        assert_eq!(m.live["live.streaming.chunk_ms"].n, 9000);
    }

    #[test]
    fn another_schema_a_negative_number_and_a_stray_key_are_refused() {
        assert!(matches!(
            Measurement::from_json(&doc("1.0", "ot-tune-cell/v0")),
            Err(MeasurementError::Schema(_))
        ));
        assert!(matches!(
            Measurement::from_json(&doc("-1.0", CELL_SCHEMA)),
            Err(MeasurementError::Number { .. })
        ));
        let stray = doc("1.0", CELL_SCHEMA).replace("\"oom_events\"", "\"ooms\":1,\"oom_events\"");
        assert!(matches!(
            Measurement::from_json(&stray),
            Err(MeasurementError::Parse(_))
        ));
    }
}
