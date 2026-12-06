//! Persisted cuBLASLt algorithms (WN-9; cudakit guide section 5).
//!
//! A cuBLASLt algorithm fixes a product's summation order and so its output bits; timing picks
//! one per process, and a near-tie can flip between processes, so run-to-run token identity
//! needs the chosen algorithm stored and reused. cuBLASLt documents `cublasLtMatmulAlgo_t` as
//! plain data valid **for the library version that produced it**, so a tune file is keyed on the
//! device, the cuBLASLt version and the model, and a file whose key differs is never reused:
//!
//! `<models volume>/engine/tune/<device>-<cuBLASLt version>-<model digest>.json`
//!
//! The key is in the name **and** in the file, and both must match: a file copied or renamed
//! from another card or library version is ignored and replaced.

use std::collections::BTreeMap;
use std::io::Write;
use std::path::{Path, PathBuf};

use cudakit::{Matmul, MatmulAlgo};
use serde::{Deserialize, Serialize};

/// The `schema` of a tune file.
pub const SCHEMA: &str = "ot-whisper-tune/v1";

/// What a tune file is valid for.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TuneKey {
    /// The device name, as the driver reports it (`cuDeviceGetName`).
    pub device: String,
    /// `cublasLtGetVersion` of the library that chose the algorithms.
    pub cublaslt_version: usize,
    /// The model's weights digest (`ModelWeights::digest`).
    pub model: String,
}

impl TuneKey {
    /// The file name: the device name made path-safe, the version and the first 16 hex digits
    /// of the model digest.
    #[must_use]
    pub fn file_name(&self) -> String {
        let device: String = self
            .device
            .chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() {
                    c.to_ascii_lowercase()
                } else {
                    '_'
                }
            })
            .collect();
        let model: String = self.model.chars().take(16).collect();
        format!("{device}-{}-{model}.json", self.cublaslt_version)
    }

    /// The file under a models volume: `<models>/engine/tune/<file name>`.
    #[must_use]
    pub fn path(&self, models: &Path) -> PathBuf {
        models.join("engine").join("tune").join(self.file_name())
    }
}

#[derive(Debug, Serialize, Deserialize)]
struct Entry {
    spec: Matmul,
    algo: MatmulAlgo,
}

#[derive(Debug, Serialize, Deserialize)]
struct TuneFile {
    schema: String,
    key: TuneKey,
    entries: Vec<Entry>,
}

/// Why a tune file was not used, or could not be written.
#[derive(Debug, thiserror::Error)]
pub enum TuneError {
    /// The file could not be read or written.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: PathBuf,
        /// The error.
        source: std::io::Error,
    },
    /// The file is not a tune document.
    #[error("{path}: not a {SCHEMA} document: {reason}")]
    Malformed {
        /// The file.
        path: PathBuf,
        /// Why.
        reason: String,
    },
}

/// How [`TuneTable::open`] found the file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Origin {
    /// No file: every product is tuned and the file written.
    Missing,
    /// The file matched the key: its algorithms are used.
    Loaded(usize),
    /// The file was for another device, library version or model, or unreadable: ignored, and
    /// replaced when the table is saved.
    Stale(String),
}

/// The algorithms of one key, as loaded and as tuned since.
#[derive(Debug)]
pub struct TuneTable {
    key: TuneKey,
    path: PathBuf,
    entries: BTreeMap<String, (Matmul, MatmulAlgo)>,
    dirty: bool,
    origin: Origin,
}

/// A stable map key for a product (cudakit's `Matmul` is `Hash` but not `Ord`).
fn spec_key(spec: &Matmul) -> String {
    format!("{spec:?}")
}

impl TuneTable {
    /// The table of `key` under the models volume `models`: the file's algorithms when its key
    /// matches, else empty.
    #[must_use]
    pub fn open(models: &Path, key: TuneKey) -> Self {
        let path = key.path(models);
        let mut table = Self {
            path,
            entries: BTreeMap::new(),
            dirty: false,
            origin: Origin::Missing,
            key,
        };
        table.origin = match std::fs::read_to_string(&table.path) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Origin::Missing,
            Err(e) => Origin::Stale(e.to_string()),
            Ok(text) => match serde_json::from_str::<TuneFile>(&text) {
                Err(e) => Origin::Stale(format!("unreadable: {e}")),
                Ok(file) if file.schema != SCHEMA => {
                    Origin::Stale(format!("schema {}", file.schema))
                }
                Ok(file) if file.key != table.key => {
                    Origin::Stale(format!("tuned for {:?}", file.key))
                }
                Ok(file) => {
                    for Entry { spec, algo } in file.entries {
                        table.entries.insert(spec_key(&spec), (spec, algo));
                    }
                    Origin::Loaded(table.entries.len())
                }
            },
        };
        table
    }

    /// How the file was found.
    #[must_use]
    pub fn origin(&self) -> &Origin {
        &self.origin
    }

    /// The key.
    #[must_use]
    pub fn key(&self) -> &TuneKey {
        &self.key
    }

    /// The stored algorithm of `spec`.
    #[must_use]
    pub fn get(&self, spec: &Matmul) -> Option<MatmulAlgo> {
        self.entries.get(&spec_key(spec)).map(|(_, a)| *a)
    }

    /// Records the algorithm chosen for `spec`.
    pub fn record(&mut self, spec: Matmul, algo: MatmulAlgo) {
        let key = spec_key(&spec);
        if self.entries.get(&key).map(|(_, a)| *a) != Some(algo) {
            self.entries.insert(key, (spec, algo));
            self.dirty = true;
        }
    }

    /// Products stored.
    #[must_use]
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// Whether no product is stored.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Writes the table when anything was recorded since it was opened: to a temporary file
    /// beside it, then renamed over it, so a reader never sees half a file. Returns whether it
    /// wrote.
    ///
    /// # Errors
    ///
    /// [`TuneError::Io`] when the directory or the file cannot be written.
    pub fn save(&mut self) -> Result<bool, TuneError> {
        if !self.dirty {
            return Ok(false);
        }
        let io = |path: &Path| {
            let path = path.to_owned();
            move |source| TuneError::Io { path, source }
        };
        let dir = self.path.parent().unwrap_or(Path::new("."));
        std::fs::create_dir_all(dir).map_err(io(dir))?;
        let file = TuneFile {
            schema: SCHEMA.to_owned(),
            key: self.key.clone(),
            entries: self
                .entries
                .values()
                .map(|(spec, algo)| Entry {
                    spec: *spec,
                    algo: *algo,
                })
                .collect(),
        };
        let text = serde_json::to_string_pretty(&file).map_err(|e| TuneError::Malformed {
            path: self.path.clone(),
            reason: e.to_string(),
        })?;
        let tmp = self.path.with_extension("json.tmp");
        let mut out = std::fs::File::create(&tmp).map_err(io(&tmp))?;
        out.write_all(text.as_bytes()).map_err(io(&tmp))?;
        out.sync_all().map_err(io(&tmp))?;
        std::fs::rename(&tmp, &self.path).map_err(io(&self.path))?;
        self.dirty = false;
        Ok(true)
    }
}

#[cfg(test)]
#[path = "tune_tests.rs"]
mod tests;
