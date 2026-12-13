//! Persisted cuBLASLt algorithms (cudakit guide section 5).
//!
//! A cuBLASLt algorithm fixes a product's summation order and so its output bits; timing picks
//! one per process, and a near-tie can flip between processes, so run-to-run token identity
//! needs the chosen algorithm stored and reused. An entry is named by a string: a whole product
//! spec for a model whose products may differ with the row count
//! ([`crate::cuda::tune::TunedPlans`], the encoders), a [`crate::cuda::invariant::ProductKey`]
//! for one that must not ([`crate::cuda::invariant::InvariantPlans`], Whisper). cuBLASLt documents `cublasLtMatmulAlgo_t` as
//! plain data valid **for the library version that produced it**, so a tune file is keyed on the
//! card, the engine build, the cuBLASLt version and the model, and a file whose key differs is
//! never reused:
//!
//! `<models volume>/engine/tune/<device>-sm<capability>-<card>-<cuBLASLt version>-<model digest>.json`
//!
//! The key is in the name **and** in the file, and both must match: a file copied or renamed
//! from another card, build or library version is ignored and replaced. The file is written once
//! per key, to a temporary file renamed over the name, so a reader never sees half a file.

use std::collections::BTreeMap;
use std::io::Write;
use std::path::{Path, PathBuf};

use cudakit::MatmulAlgo;
use serde::{Deserialize, Serialize};

/// The `schema` of a tune file.
///
/// v2 names an entry by a string. A v1 file, whose entries are whole product specs, is ignored
/// and replaced on the next save: its algorithms were chosen per row count.
pub const SCHEMA: &str = "ot-whisper-tune/v2";

/// What a tune file is valid for.
///
/// Every field is in the file, and a file whose key differs in any of them is never applied: a
/// cuBLASLt algorithm is plain data valid for the library version, the engine build and the
/// card that produced it. NVIDIA's cuBLAS documentation (section 2.1.4, "Results
/// Reproducibility") promises the same bits at every run only "on GPUs with the same
/// architecture and the same number of SMs", and not across toolkit versions; the card's UUID
/// and compute capability, the library version and the build are therefore all in the key.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TuneKey {
    /// The device name, as the driver reports it (`cuDeviceGetName`).
    pub device: String,
    /// The card: its driver UUID as 32 hex digits. A second card of the same model tunes for
    /// itself, and a replaced card never inherits the old one's file.
    pub card: String,
    /// The compute capability, `major.minor`.
    pub capability: String,
    /// `cublasLtGetVersion` of the library that chose the algorithms.
    pub cublaslt_version: usize,
    /// The engine build that wrote the file ([`TuneKey::BUILD`]): the products it runs, and so
    /// the entries that make sense, change with the build.
    pub build: String,
    /// The model's weights digest (`ModelWeights::digest`). The weights' precision is part of
    /// it, and the operand types are part of every entry's product key.
    pub model: String,
}

impl TuneKey {
    /// The engine build: the workspace version every engine crate carries.
    pub const BUILD: &'static str = env!("CARGO_PKG_VERSION");

    /// The key of `model` on `gpu`, for this build.
    ///
    /// # Errors
    ///
    /// cudakit's error when the driver cannot name the card or the library its version.
    pub fn for_gpu(gpu: &cudakit::Gpu, model: String) -> Result<Self, cudakit::Error> {
        let context = gpu.context();
        let name = context.name().map_err(cudakit::Error::Driver)?;
        let uuid = context.uuid().map_err(cudakit::Error::Driver)?;
        let capability = gpu.compute_capability();
        Ok(Self::new(
            name,
            uuid.bytes
                .iter()
                .map(|b| format!("{:02x}", *b as u8))
                .collect(),
            format!("{}.{}", capability.major, capability.minor),
            gpu.cublaslt_version()?,
            model,
        ))
    }

    /// A key for this build.
    #[must_use]
    pub fn new(
        device: String,
        card: String,
        capability: String,
        cublaslt_version: usize,
        model: String,
    ) -> Self {
        Self {
            device,
            card,
            capability,
            cublaslt_version,
            build: Self::BUILD.to_owned(),
            model,
        }
    }

    /// The file name: the device name made path-safe, the capability, the first 8 hex digits of
    /// the card, the version and the first 16 hex digits of the model digest.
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
        let capability: String = self
            .capability
            .chars()
            .filter(char::is_ascii_digit)
            .collect();
        let card: String = self.card.chars().take(8).collect();
        let model: String = self.model.chars().take(16).collect();
        format!(
            "{device}-sm{capability}-{card}-{}-{model}.json",
            self.cublaslt_version
        )
    }

    /// The file under a models volume: `<models>/engine/tune/<file name>`.
    #[must_use]
    pub fn path(&self, models: &Path) -> PathBuf {
        models.join("engine").join("tune").join(self.file_name())
    }
}

#[derive(Debug, Serialize, Deserialize)]
struct Entry {
    key: String,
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
    entries: BTreeMap<String, MatmulAlgo>,
    dirty: bool,
    origin: Origin,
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
                    for Entry { key, algo } in file.entries {
                        table.entries.insert(key, algo);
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

    /// The stored algorithm of the product named `key`.
    #[must_use]
    pub fn get(&self, key: &str) -> Option<MatmulAlgo> {
        self.entries.get(key).copied()
    }

    /// Records the algorithm chosen for the product named `key`.
    pub fn record(&mut self, key: String, algo: MatmulAlgo) {
        if self.entries.get(&key) != Some(&algo) {
            self.entries.insert(key, algo);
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
                .iter()
                .map(|(key, algo)| Entry {
                    key: key.clone(),
                    algo: *algo,
                })
                .collect(),
        };
        let text = serde_json::to_string_pretty(&file).map_err(|e| TuneError::Malformed {
            path: self.path.clone(),
            reason: e.to_string(),
        })?;
        let tmp = self
            .path
            .with_extension(format!("json.tmp{}", std::process::id()));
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
