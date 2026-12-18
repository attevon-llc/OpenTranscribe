//! The load-mix file, `ot-load-mix/v1`: what the load generator plays (and the tuner's cell
//! runner replays for every candidate).
//!
//! ```json
//! {
//!   "schema": "ot-load-mix/v1",
//!   "name": "g5",
//!   "seed": 1,
//!   "batch": {
//!     "arrival": {"kind": "closed_loop", "clients": 4},
//!     "source": {"kind": "scratch_path"},
//!     "class": "bulk",
//!     "asr": {"family": "auto", "language": "en"},
//!     "diarize": true,
//!     "corpora": [{"manifest": "parity_ami_test16.json", "root": "/mnt/nas/datasets/speech"}]
//!   },
//!   "live": [
//!     {"engine": "nvidia_streaming", "sessions": 32, "stagger_s": 10,
//!      "corpus": {"manifest": "parity_ami_test16.json", "root": "/mnt/nas/datasets/speech"}}
//!   ]
//! }
//! ```
//!
//! A relative `manifest` is read from the mix file's own directory. Everything is validated at
//! parse time, so a run never starts on a mix it cannot play.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

/// `schema` of a mix file.
pub(crate) const MIX_SCHEMA: &str = "ot-load-mix/v1";

/// Engines a live session may ask for (`start.engine` of protocol v1).
pub(crate) const LIVE_ENGINES: [&str; 4] = ["auto", "nvidia_streaming", "parakeet", "whisper"];

/// A load mix.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LoadMix {
    /// `MIX_SCHEMA`.
    pub schema: String,
    /// A name for reports.
    #[serde(default)]
    pub name: String,
    /// Seed of every random choice of the run.
    pub seed: u64,
    /// The batch side: jobs submitted over gRPC. Absent for a live-only mix.
    #[serde(default)]
    pub batch: Option<BatchSpec>,
    /// The live side: one entry per engine. Empty for a batch-only mix.
    #[serde(default)]
    pub live: Vec<LiveSpec>,
}

/// How batch jobs arrive.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Arrival {
    /// `clients` independent loops, each submitting its next job when the last one is done:
    /// the engine is kept saturated, which is how throughput is measured.
    ClosedLoop {
        /// Concurrent clients.
        clients: u32,
    },
    /// Open-loop arrivals at a Poisson rate: how a fleet of users loads an engine.
    Poisson {
        /// Mean jobs per second.
        rate_per_s: f64,
    },
}

/// Where the engine reads each job's media.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum SourceSpec {
    /// The corpus path itself, which must lie under the engine's `scratch.root`.
    ScratchPath,
    /// An object `key_prefix` + the corpus file name, in `bucket`.
    S3 {
        /// Bucket.
        bucket: String,
        /// Prefix of every key.
        key_prefix: String,
    },
}

/// Admission class of the batch jobs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum JobClass {
    /// `interactive`.
    Interactive,
    /// `bulk`.
    Bulk,
    /// `backfill`.
    Backfill,
}

/// Recogniser family of the batch jobs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AsrFamily {
    /// The engine picks.
    Auto,
    /// Parakeet.
    Parakeet,
    /// Whisper.
    Whisper,
}

/// Recognition settings of the batch jobs.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AsrSpec {
    /// Family.
    pub family: AsrFamily,
    /// ISO 639-1 code; empty detects.
    #[serde(default)]
    pub language: String,
}

/// How a corpus manifest is written.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CorpusFormat {
    /// `docs/results/benchmark-corpus/parity_*.json`: `files[].{recording_id, filename, duration_s}`.
    #[default]
    Parity,
    /// `sha256sum` output: `<hex>  <file name>` per line (the video fixtures of S13).
    Sha256List,
}

/// A list of recordings.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Corpus {
    /// The manifest file.
    pub manifest: PathBuf,
    /// Directory its file names are under.
    pub root: PathBuf,
    /// Its format.
    #[serde(default)]
    pub format: CorpusFormat,
    /// A manifest that does not exist is skipped (and said so in the report) instead of failing
    /// the run: for fixtures that are built once and kept out of the repository.
    #[serde(default)]
    pub optional: bool,
}

/// The batch side of a mix.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BatchSpec {
    /// How jobs arrive.
    pub arrival: Arrival,
    /// Where the engine reads the media.
    pub source: SourceSpec,
    /// Admission class.
    pub class: JobClass,
    /// Recognition.
    pub asr: AsrSpec,
    /// Run diarization with each job.
    #[serde(default = "default_true")]
    pub diarize: bool,
    /// The recordings drawn from, in this order before the seeded shuffle.
    pub corpora: Vec<Corpus>,
}

const fn default_true() -> bool {
    true
}

/// One live engine's sessions.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveSpec {
    /// One of `LIVE_ENGINES`.
    pub engine: String,
    /// Sessions of this engine.
    pub sessions: u32,
    /// Connects are spread over this many seconds.
    pub stagger_s: f64,
    /// The recordings the sessions replay at real time.
    pub corpus: Corpus,
}

/// Why a mix cannot be used.
#[derive(Debug, thiserror::Error)]
pub enum MixError {
    /// The file could not be read.
    #[error("{path}: {source}")]
    Read {
        /// The file.
        path: String,
        /// The cause.
        #[source]
        source: std::io::Error,
    },
    /// Not an `ot-load-mix/v1` document.
    #[error("not an ot-load-mix/v1 document: {0}")]
    Parse(#[from] serde_json::Error),
    /// A value the generator cannot play.
    #[error("{0}")]
    Invalid(String),
}

impl LoadMix {
    /// Reads and validates a mix file.
    ///
    /// # Errors
    ///
    /// [`MixError`] for an unreadable file, another schema, an unknown key, or a value that
    /// cannot be played.
    pub(crate) fn from_file(path: &Path) -> Result<Self, MixError> {
        let text = std::fs::read_to_string(path).map_err(|source| MixError::Read {
            path: path.display().to_string(),
            source,
        })?;
        Self::from_json(&text)
    }

    /// Parses and validates a mix document.
    ///
    /// # Errors
    ///
    /// As `LoadMix::from_file`.
    pub fn from_json(text: &str) -> Result<Self, MixError> {
        let mix: Self = serde_json::from_str(text)?;
        mix.validate()?;
        Ok(mix)
    }

    fn validate(&self) -> Result<(), MixError> {
        let bad = |m: String| Err(MixError::Invalid(m));
        if self.schema != MIX_SCHEMA {
            return bad(format!(
                "schema is `{}`, expected `{MIX_SCHEMA}`",
                self.schema
            ));
        }
        if self.batch.is_none() && self.live.is_empty() {
            return bad("the mix has neither a batch side nor a live side".into());
        }
        if let Some(batch) = &self.batch {
            match batch.arrival {
                Arrival::ClosedLoop { clients: 0 } => {
                    return bad("batch.arrival.clients must be at least 1".into());
                }
                Arrival::Poisson { rate_per_s }
                    if !(rate_per_s.is_finite() && rate_per_s > 0.0) =>
                {
                    return bad(format!(
                        "batch.arrival.rate_per_s is {rate_per_s}; it must be a positive number"
                    ));
                }
                _ => {}
            }
            if batch.corpora.is_empty() {
                return bad("batch.corpora is empty".into());
            }
        }
        for spec in &self.live {
            if !LIVE_ENGINES.contains(&spec.engine.as_str()) {
                return bad(format!(
                    "live engine `{}` is none of {}",
                    spec.engine,
                    LIVE_ENGINES.join(", ")
                ));
            }
            if spec.sessions == 0 {
                return bad(format!("live engine `{}` has 0 sessions", spec.engine));
            }
            if !(spec.stagger_s.is_finite() && spec.stagger_s >= 0.0) {
                return bad(format!(
                    "live engine `{}`: stagger_s is {}",
                    spec.engine, spec.stagger_s
                ));
            }
        }
        Ok(())
    }

    /// Live sessions over every engine.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn live_sessions(&self) -> u32 {
        self.live.iter().map(|l| l.sessions).sum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GOOD: &str = r#"{"schema":"ot-load-mix/v1","name":"t","seed":3,
      "batch":{"arrival":{"kind":"closed_loop","clients":2},"source":{"kind":"scratch_path"},
        "class":"bulk","asr":{"family":"auto","language":"en"},
        "corpora":[{"manifest":"m.json","root":"/r"}]},
      "live":[{"engine":"parakeet","sessions":8,"stagger_s":5,
        "corpus":{"manifest":"m.json","root":"/r"}}]}"#;

    #[test]
    fn a_mix_round_trips_and_defaults_diarization_on() {
        let mix = LoadMix::from_json(GOOD).unwrap();
        assert!(mix.batch.as_ref().unwrap().diarize);
        assert_eq!(mix.live_sessions(), 8);
        let again = LoadMix::from_json(&serde_json::to_string(&mix).unwrap()).unwrap();
        assert_eq!(mix, again);
    }

    #[test]
    fn what_the_generator_cannot_play_is_refused_at_parse_time() {
        let refused = |from: &str, to: &str| {
            LoadMix::from_json(&GOOD.replace(from, to))
                .expect_err(to)
                .to_string()
        };
        assert!(refused("ot-load-mix/v1", "ot-load-mix/v0").contains("schema"));
        assert!(refused("\"clients\":2", "\"clients\":0").contains("clients"));
        assert!(refused("\"parakeet\"", "\"vosk\"").contains("vosk"));
        assert!(refused("\"sessions\":8", "\"sessions\":0").contains("0 sessions"));
        assert!(refused("\"stagger_s\":5", "\"stagger_s\":-1").contains("stagger_s"));
        assert!(refused("\"seed\":3", "\"seed\":3,\"typo\":1").contains("typo"));
        let poisson = GOOD.replace(
            "{\"kind\":\"closed_loop\",\"clients\":2}",
            "{\"kind\":\"poisson\",\"rate_per_s\":0}",
        );
        assert!(
            LoadMix::from_json(&poisson)
                .unwrap_err()
                .to_string()
                .contains("rate_per_s")
        );
    }

    #[test]
    fn a_mix_with_nothing_to_play_is_refused() {
        let empty = r#"{"schema":"ot-load-mix/v1","seed":1}"#;
        assert!(
            LoadMix::from_json(empty)
                .unwrap_err()
                .to_string()
                .contains("neither")
        );
    }
}
