//! The constraints a candidate must meet before its throughput counts.
//!
//! - every server-side live p95 of section 6.1, measured with batch load running;
//! - VRAM headroom of at least 8% of the budget at the NVML peak;
//! - no out-of-memory event and no `RESOURCE_EXHAUSTED` at the advertised capacity.
//!
//! The live bounds are read from `docs/results/benchmark-corpus/parity_thresholds.json`, the file the
//! live gate scores against, so the tuner and the gate cannot disagree about a bound.

use std::collections::BTreeMap;
use std::fmt;

use serde::{Deserialize, Serialize};

use super::measure::Measurement;

/// Fraction of `gpu.vram_budget_mb` that must stay free at the NVML peak.
pub(crate) const MIN_HEADROOM: f64 = 0.08;

/// The live rows tuning moves: batch sizes and queue delays change when a chunk, a word or a
/// speaker label reaches the browser. Rows about the voiceprint index and transport do not depend
/// on a batcher.
pub(crate) const DEFAULT_LIVE_KEYS: [&str; 4] = [
    "live.streaming.chunk_ms",
    "live.streaming.first_word_ms",
    "live.streaming.eou_final_ms",
    "live.diar.label_ms",
];

/// What a candidate is judged against.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub(crate) struct Constraints {
    /// Bound on the p95 of each gate key, milliseconds.
    pub live_p95_ms: BTreeMap<String, f64>,
    /// [`MIN_HEADROOM`].
    pub min_headroom: f64,
}

/// Why the thresholds could not be read.
#[derive(Debug, thiserror::Error)]
pub(crate) enum ThresholdsError {
    /// Not JSON.
    #[error("thresholds file: {0}")]
    Parse(#[from] serde_json::Error),
    /// A requested row has no p95 bound in the file.
    #[error("no `{0}.p95` numeric bound in the thresholds file")]
    Missing(String),
}

/// The part of `parity_thresholds.json` the tuner reads: the `metrics` table, each row's bound.
#[derive(Deserialize)]
struct ThresholdsFile {
    metrics: BTreeMap<String, Rule>,
}

#[derive(Deserialize)]
struct Rule {
    bound: Option<f64>,
}

impl Constraints {
    /// The bounds of `keys` from the thresholds file's text.
    ///
    /// # Errors
    ///
    /// [`ThresholdsError`] for malformed JSON or a key with no p95 bound: a row the tuner was
    /// asked to hold and cannot find would otherwise pass silently.
    pub(crate) fn from_thresholds<S: AsRef<str>>(
        text: &str,
        keys: &[S],
    ) -> Result<Self, ThresholdsError> {
        let file: ThresholdsFile = serde_json::from_str(text)?;
        let mut live_p95_ms = BTreeMap::new();
        for key in keys {
            let key = key.as_ref();
            let bound = file
                .metrics
                .get(&format!("{key}.p95"))
                .and_then(|r| r.bound)
                .ok_or_else(|| ThresholdsError::Missing(key.to_owned()))?;
            live_p95_ms.insert(key.to_owned(), bound);
        }
        Ok(Self {
            live_p95_ms,
            min_headroom: MIN_HEADROOM,
        })
    }

    /// Every way `m` breaks the constraints, given the budget of the configuration it ran under.
    #[must_use]
    pub(crate) fn check(&self, m: &Measurement, vram_budget_mb: u64) -> Vec<Violation> {
        let mut found = Vec::new();
        if m.live_sessions > 0 {
            for (key, bound) in &self.live_p95_ms {
                match m.live.get(key) {
                    Some(row) if row.n > 0 => {
                        if row.p95_ms > *bound {
                            found.push(Violation::LiveP95 {
                                key: key.clone(),
                                observed_ms: row.p95_ms,
                                bound_ms: *bound,
                            });
                        }
                    }
                    _ => found.push(Violation::LiveUnmeasured { key: key.clone() }),
                }
            }
        }
        let limit = (vram_budget_mb as f64 * (1.0 - self.min_headroom)).floor() as u64;
        if m.vram_peak_mb > limit {
            found.push(Violation::Headroom {
                peak_mb: m.vram_peak_mb,
                limit_mb: limit,
            });
        }
        if m.oom_events > 0 {
            found.push(Violation::OutOfMemory {
                events: m.oom_events,
            });
        }
        if m.resource_exhausted > 0 {
            found.push(Violation::ResourceExhausted {
                answers: m.resource_exhausted,
            });
        }
        found
    }
}

/// One broken constraint.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub(crate) enum Violation {
    /// A live p95 above its bound.
    LiveP95 {
        /// Gate key.
        key: String,
        /// Measured p95, ms.
        observed_ms: f64,
        /// Allowed p95, ms.
        bound_ms: f64,
    },
    /// The mix kept live sessions open and the row was never observed: an unmeasured row is not
    /// a passing one.
    LiveUnmeasured {
        /// Gate key.
        key: String,
    },
    /// NVML peak above budget minus the headroom.
    Headroom {
        /// Measured peak, MB.
        peak_mb: u64,
        /// Highest peak that leaves the headroom, MB.
        limit_mb: u64,
    },
    /// The engine ran out of memory.
    OutOfMemory {
        /// Events logged.
        events: u64,
    },
    /// The engine refused work at the advertised capacity.
    ResourceExhausted {
        /// Answers given.
        answers: u64,
    },
}

impl fmt::Display for Violation {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::LiveP95 {
                key,
                observed_ms,
                bound_ms,
            } => write!(f, "{key} p95 {observed_ms:.1} ms > {bound_ms:.1} ms"),
            Self::LiveUnmeasured { key } => write!(f, "{key} p95 never measured"),
            Self::Headroom { peak_mb, limit_mb } => {
                write!(f, "VRAM peak {peak_mb} MB > {limit_mb} MB (8% headroom)")
            }
            Self::OutOfMemory { events } => write!(f, "{events} out-of-memory event(s)"),
            Self::ResourceExhausted { answers } => {
                write!(f, "{answers} RESOURCE_EXHAUSTED answer(s)")
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tune::measure::{CELL_SCHEMA, LiveP95};

    const THRESHOLDS: &str = r#"{"schema": "x", "metrics": {
        "live.streaming.chunk_ms.p95": {"family": "live", "bound": 150},
        "live.streaming.chunk_ms.p50": {"family": "live", "bound": 60}
    }}"#;

    fn constraints() -> Constraints {
        Constraints::from_thresholds(THRESHOLDS, &["live.streaming.chunk_ms"]).unwrap()
    }

    fn measurement(p95: f64, peak: u64) -> Measurement {
        Measurement {
            schema: CELL_SCHEMA.into(),
            audio_s_per_s: 100.0,
            live_sessions: 32,
            live: BTreeMap::from([(
                "live.streaming.chunk_ms".to_owned(),
                LiveP95 {
                    p95_ms: p95,
                    n: 500,
                },
            )]),
            vram_peak_mb: peak,
            oom_events: 0,
            resource_exhausted: 0,
            batch_refusals: 0,
        }
    }

    #[test]
    fn the_bound_comes_from_the_p95_rule_not_the_p50() {
        assert_eq!(constraints().live_p95_ms["live.streaming.chunk_ms"], 150.0);
    }

    #[test]
    fn a_row_the_file_lacks_is_an_error_not_a_pass() {
        let err = Constraints::from_thresholds(THRESHOLDS, &["live.diar.label_ms"]).unwrap_err();
        assert!(matches!(err, ThresholdsError::Missing(k) if k == "live.diar.label_ms"));
    }

    #[test]
    fn headroom_is_eight_percent_of_the_budget() {
        let c = constraints();
        assert!(c.check(&measurement(100.0, 10_900), 11_908).is_empty());
        assert_eq!(
            c.check(&measurement(100.0, 11_000), 11_800),
            [Violation::Headroom {
                peak_mb: 11_000,
                limit_mb: 10_856
            }]
        );
    }

    #[test]
    fn a_live_p95_over_its_bound_and_an_unmeasured_row_both_violate() {
        let c = constraints();
        assert_eq!(c.check(&measurement(151.0, 1_000), 11_908).len(), 1);
        let mut silent = measurement(100.0, 1_000);
        silent.live.clear();
        assert_eq!(
            c.check(&silent, 11_908),
            [Violation::LiveUnmeasured {
                key: "live.streaming.chunk_ms".into()
            }]
        );
        silent.live_sessions = 0;
        assert!(
            c.check(&silent, 11_908).is_empty(),
            "a batch-only mix has no live rows"
        );
    }

    #[test]
    fn any_oom_or_resource_exhausted_violates() {
        let mut m = measurement(100.0, 1_000);
        m.oom_events = 1;
        m.resource_exhausted = 3;
        assert_eq!(constraints().check(&m, 11_908).len(), 2);
    }
}
