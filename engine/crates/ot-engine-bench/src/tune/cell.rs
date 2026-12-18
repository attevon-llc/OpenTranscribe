//! A cell: one candidate configuration, run more than once, with its results cached on disk.
//!
//! The cache key is the sha256 of the effective configuration (the engine's own canonical hash),
//! the load mix, the run length and the run count, so a re-run of the same command resumes where
//! the last one stopped and any change of load or length measures afresh. Verdicts are never
//! cached: a changed threshold re-judges the stored measurements.

use std::path::{Path, PathBuf};

use ot_engine_config::EngineConfig;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use super::constraints::{Constraints, Violation};
use super::measure::{CellEvaluator, EvalError, Measurement, RunSpec};

/// The measurements of one candidate.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub(crate) struct CellRecord {
    /// Cache key.
    pub key: String,
    /// sha256 of the candidate's effective configuration.
    pub config_sha256: String,
    /// Length of each run, seconds.
    pub seconds: u64,
    /// The runs, in order.
    pub runs: Vec<Measurement>,
}

impl CellRecord {
    /// Mean throughput of the runs, audio seconds per second.
    #[must_use]
    pub(crate) fn throughput(&self) -> f64 {
        self.runs.iter().map(|m| m.audio_s_per_s).sum::<f64>() / self.runs.len().max(1) as f64
    }

    /// Run-to-run spread: the range of the throughputs.
    #[must_use]
    pub(crate) fn spread(&self) -> f64 {
        let (lo, hi) = self
            .runs
            .iter()
            .map(|m| m.audio_s_per_s)
            .fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), t| {
                (lo.min(t), hi.max(t))
            });
        if hi >= lo { hi - lo } else { 0.0 }
    }

    /// Highest NVML peak of any run, MB.
    #[must_use]
    pub(crate) fn vram_peak_mb(&self) -> u64 {
        self.runs.iter().map(|m| m.vram_peak_mb).max().unwrap_or(0)
    }

    /// Every constraint any run broke, once each. A cell is feasible only if every run is.
    #[must_use]
    pub(crate) fn violations(
        &self,
        constraints: &Constraints,
        vram_budget_mb: u64,
    ) -> Vec<Violation> {
        let mut found: Vec<Violation> = Vec::new();
        for run in &self.runs {
            for v in constraints.check(run, vram_budget_mb) {
                if !found.iter().any(|f| same_kind(f, &v)) {
                    found.push(v);
                }
            }
        }
        found
    }
}

/// Two violations of the same row: the first run's number stands for the pair.
fn same_kind(a: &Violation, b: &Violation) -> bool {
    match (a, b) {
        (Violation::LiveP95 { key: x, .. }, Violation::LiveP95 { key: y, .. })
        | (Violation::LiveUnmeasured { key: x }, Violation::LiveUnmeasured { key: y }) => x == y,
        _ => std::mem::discriminant(a) == std::mem::discriminant(b),
    }
}

/// What a cell's key is made of besides the configuration.
#[derive(Debug, Clone)]
pub(crate) struct CellContext {
    /// Identifies the load mix (the sha256 of the mix file).
    pub mix_id: String,
    /// Runs per cell.
    pub runs: u32,
}

impl CellContext {
    fn key(&self, config: &EngineConfig, seconds: u64) -> (String, String) {
        let config_sha = ot_engine_config::sha256(config);
        let mut h = Sha256::new();
        for part in [
            config_sha.as_str(),
            &self.mix_id,
            &seconds.to_string(),
            &self.runs.to_string(),
        ] {
            h.update(part.as_bytes());
            h.update([0]);
        }
        let key = base16ct::lower::encode_string(&h.finalize());
        (key, config_sha)
    }
}

/// Why a cell could not be run or stored.
#[derive(Debug, thiserror::Error)]
pub(crate) enum CellError {
    /// The evaluator produced no measurement.
    #[error(transparent)]
    Eval(#[from] EvalError),
    /// The cache could not be read or written.
    #[error("cell cache {path}: {source}")]
    Cache {
        /// The file.
        path: String,
        /// The cause.
        #[source]
        source: std::io::Error,
    },
    /// A cached cell is not valid JSON.
    #[error("cell cache {path}: {source}")]
    Corrupt {
        /// The file.
        path: String,
        /// The cause.
        #[source]
        source: serde_json::Error,
    },
}

/// A cell and whether its measurements came from the cache.
#[derive(Debug, Clone)]
pub(crate) struct Cell {
    /// The measurements.
    pub record: CellRecord,
    /// True when no run was made for it this time.
    pub cached: bool,
}

/// The on-disk cache, one JSON file per cell.
#[derive(Debug, Clone)]
pub(crate) struct CellCache {
    dir: PathBuf,
}

impl CellCache {
    /// A cache in `dir`, created on first store.
    #[must_use]
    pub(crate) fn new(dir: &Path) -> Self {
        Self {
            dir: dir.to_path_buf(),
        }
    }

    fn file(&self, key: &str) -> PathBuf {
        self.dir.join(format!("{key}.json"))
    }

    fn load(&self, key: &str) -> Result<Option<CellRecord>, CellError> {
        let path = self.file(key);
        let shown = path.display().to_string();
        match std::fs::read_to_string(&path) {
            Ok(text) => {
                serde_json::from_str(&text)
                    .map(Some)
                    .map_err(|source| CellError::Corrupt {
                        path: shown,
                        source,
                    })
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(source) => Err(CellError::Cache {
                path: shown,
                source,
            }),
        }
    }

    fn store(&self, record: &CellRecord) -> Result<(), CellError> {
        let path = self.file(&record.key);
        let shown = path.display().to_string();
        let io = |source| CellError::Cache {
            path: shown.clone(),
            source,
        };
        std::fs::create_dir_all(&self.dir).map_err(io)?;
        let tmp = path.with_extension("json.part");
        let text = serde_json::to_string_pretty(record).map_err(|source| CellError::Corrupt {
            path: shown.clone(),
            source,
        })?;
        std::fs::write(&tmp, text).map_err(io)?;
        std::fs::rename(&tmp, &path).map_err(io)
    }

    /// The cell for `config` at `seconds`: from the cache, or run `ctx.runs` times and stored.
    ///
    /// # Errors
    ///
    /// [`CellError`] when a run fails or the cache cannot be read or written.
    pub(crate) fn cell(
        &self,
        evaluator: &mut dyn CellEvaluator,
        ctx: &CellContext,
        config: &EngineConfig,
        seconds: u64,
    ) -> Result<Cell, CellError> {
        let (key, config_sha256) = ctx.key(config, seconds);
        if let Some(record) = self.load(&key)? {
            return Ok(Cell {
                record,
                cached: true,
            });
        }
        let runs = (0..ctx.runs)
            .map(|repeat| evaluator.measure(config, RunSpec { seconds, repeat }))
            .collect::<Result<Vec<_>, _>>()?;
        let record = CellRecord {
            key,
            config_sha256,
            seconds,
            runs,
        };
        self.store(&record)?;
        Ok(Cell {
            record,
            cached: false,
        })
    }
}
