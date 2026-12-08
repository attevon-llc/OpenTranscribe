//! Model descriptors: what each ASR model is (family, runtimes, languages, tasks, timing
//! constants, licence), read from `engine/config/models.gen.json` (schema `ot-engine-models/v1`).
//!
//! The file is generated from the Python catalog (`backend/app/core/local_asr_catalog.py`, L2-H),
//! so the engine and the app never keep two lists. It is parsed with `serde_json` and every
//! object rejects unknown keys (`deny_unknown_fields`), so a generator that writes a field this
//! reader does not know fails here instead of being ignored. Where the files are pinned
//! (repository, revision, sha256) is a different file, `engine/models/manifest.toml`
//! (Wave 2 plan section 2.5).

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use crate::types::{Family, Task};

/// The schema name this reader accepts.
pub const SCHEMA: &str = "ot-engine-models/v1";

/// The generated descriptors compiled into the binary.
const EMBEDDED: &str = include_str!("../../../config/models.gen.json");

/// Why a descriptor document or lookup failed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum DescriptorError {
    /// The document is not valid JSON for the schema (an unknown key included).
    #[error("model descriptors do not parse: {0}")]
    Parse(String),
    /// The document parsed but breaks a rule of the schema.
    #[error("model descriptors are invalid: {0}")]
    Invalid(String),
    /// No descriptor has this id.
    #[error("no model descriptor for {0:?}")]
    Unknown(String),
    /// A revision that is not a Hub commit hash (40 lower-case hex digits).
    #[error("revision {0:?} is not a 40-digit commit hash")]
    Revision(String),
}

/// A runtime that can serve a model.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Runtime {
    /// CTranslate2 through `ct2rs-sys` (L2-B).
    Ct2,
    /// The engine's own Whisper runtime, `ot-whisper` (track WN).
    Native,
    /// scriptrs (Parakeet, L2-A).
    Scriptrs,
}

/// Which catalog tier a model belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Tier {
    /// Offered by default.
    Default,
    /// The lightweight tier (L2-I).
    Light,
    /// Downloaded by the operator after a licence acknowledgement (L2-L).
    Restricted,
}

/// A text normaliser applied to a model's words.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum WordNormaliser {
    /// Words are used as the model writes them.
    None,
    /// CrisperWhisper's verbatim marks are normalised (L2-B).
    Crisperwhisper,
}

/// The languages a model transcribes: a named set or an explicit list of codes.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(untagged)]
pub enum LanguageSet {
    /// A set named by the catalog, for example `whisper-99`.
    Named(String),
    /// Explicit language codes.
    Codes(Vec<String>),
}

/// A model's licence, as the catalog states it.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Licence {
    /// SPDX id or the licence's own name.
    pub id: String,
    /// Whether commercial use is allowed.
    pub commercial_use: bool,
    /// Whether the operator must accept the licence before the download (L4-I).
    pub acceptance_required: bool,
    /// Where the licence text is.
    pub url: String,
}

/// What one model is (Wave 2 plan section 2.5, the descriptor field table).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelDescriptor {
    /// The key used in profiles and in the manifest, e.g. `whisper-large-v3-turbo`.
    pub engine_id: String,
    /// What the database and the UI store, unchanged from v0.7.0, e.g. `large-v3-turbo`.
    pub catalog_id: String,
    /// The Hugging Face repository, which names the hub-cache directory.
    pub repo_id: String,
    /// The model family.
    pub family: Family,
    /// Runtimes that can serve it.
    pub runtimes: Vec<Runtime>,
    /// Catalog tier.
    pub tier: Tier,
    /// Languages it transcribes.
    pub languages: LanguageSet,
    /// Tasks the weights support.
    pub tasks: Vec<Task>,
    /// Forces `language = en`.
    pub english_only: bool,
    /// Resolution of the model's timestamps: 20 for Whisper, 80 for Parakeet TDT.
    pub timestamp_grid_ms: u16,
    /// The per-model constant bias added to every word time (0 for Whisper).
    pub timing_offset_ms: i32,
    /// Normaliser applied to the words.
    pub word_normaliser: WordNormaliser,
    /// Licence facts.
    pub licence: Licence,
}

impl ModelDescriptor {
    /// The hub-cache snapshot directory of this model at `revision`:
    /// `<hub_cache>/models--<org>--<name>/snapshots/<revision>`, the layout `huggingface_hub`
    /// writes. The revision is the manifest set's pinned commit (plan section 2.5), never a
    /// branch name, so a moved branch cannot change which files are loaded.
    ///
    /// # Errors
    ///
    /// [`DescriptorError::Revision`] unless `revision` is 40 lower-case hex digits.
    pub fn cache_dir(&self, hub_cache: &Path, revision: &str) -> Result<PathBuf, DescriptorError> {
        let is_commit = revision.len() == 40
            && revision
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        if !is_commit {
            return Err(DescriptorError::Revision(revision.to_owned()));
        }
        let repo_dir = format!("models--{}", self.repo_id.replace('/', "--"));
        Ok(hub_cache.join(repo_dir).join("snapshots").join(revision))
    }

    /// Whether a `hosted` catalog offers the model: its licence allows commercial use and it
    /// gives word times (`timestamp_grid_ms` is positive for every validated descriptor).
    #[must_use]
    pub fn offered_when_hosted(&self) -> bool {
        self.licence.commercial_use && self.timestamp_grid_ms > 0
    }

    /// Whether the model's weights support `task`.
    #[must_use]
    pub fn supports(&self, task: Task) -> bool {
        self.tasks.contains(&task)
    }

    /// Whether the model transcribes `code`: an explicit list answers by membership, and a set
    /// the catalog names (`whisper-99`) is every language the family has.
    #[must_use]
    pub fn speaks(&self, code: &str) -> bool {
        match &self.languages {
            LanguageSet::Codes(codes) => codes.iter().any(|c| c == code),
            LanguageSet::Named(_) => true,
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Document {
    schema: String,
    models: Vec<ModelDescriptor>,
}

/// A validated set of model descriptors.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Descriptors {
    models: Vec<ModelDescriptor>,
}

impl Descriptors {
    /// The descriptors compiled into the binary (`engine/config/models.gen.json`).
    ///
    /// # Errors
    ///
    /// As [`Descriptors::from_str`]; a test keeps the shipped file valid.
    pub fn embedded() -> Result<Self, DescriptorError> {
        Self::from_str(EMBEDDED)
    }

    /// Parses and validates a descriptor document.
    ///
    /// # Errors
    ///
    /// [`DescriptorError::Parse`] for bad JSON, an unknown key or a wrong type;
    /// [`DescriptorError::Invalid`] for a wrong schema name, a duplicate `engine_id` or
    /// `catalog_id`, an empty `runtimes` or `tasks` list, a `repo_id` that is not `org/name`, or
    /// a zero timestamp grid.
    #[expect(
        clippy::should_implement_trait,
        reason = "the plan names it `from_str`; `FromStr` is implemented too and calls this"
    )]
    pub fn from_str(text: &str) -> Result<Self, DescriptorError> {
        let doc: Document =
            serde_json::from_str(text).map_err(|e| DescriptorError::Parse(e.to_string()))?;
        if doc.schema != SCHEMA {
            return Err(DescriptorError::Invalid(format!(
                "schema is {:?}, expected {SCHEMA:?}",
                doc.schema
            )));
        }
        let mut engine_ids = BTreeSet::new();
        let mut catalog_ids = BTreeSet::new();
        for m in &doc.models {
            let id = &m.engine_id;
            if !engine_ids.insert(id.as_str()) {
                return Err(DescriptorError::Invalid(format!(
                    "duplicate engine_id {id:?}"
                )));
            }
            if !catalog_ids.insert(m.catalog_id.as_str()) {
                return Err(DescriptorError::Invalid(format!(
                    "duplicate catalog_id {:?}",
                    m.catalog_id
                )));
            }
            if m.runtimes.is_empty() || m.tasks.is_empty() {
                return Err(DescriptorError::Invalid(format!(
                    "{id}: runtimes and tasks must not be empty"
                )));
            }
            let repo_ok = m.repo_id.split_once('/').is_some_and(|(org, name)| {
                !org.is_empty() && !name.is_empty() && !name.contains('/')
            });
            if !repo_ok {
                return Err(DescriptorError::Invalid(format!(
                    "{id}: repo_id {:?} is not org/name",
                    m.repo_id
                )));
            }
            if m.timestamp_grid_ms == 0 {
                return Err(DescriptorError::Invalid(format!(
                    "{id}: timestamp_grid_ms must be positive"
                )));
            }
        }
        Ok(Self { models: doc.models })
    }

    /// Every descriptor, in file order.
    #[must_use]
    pub fn all(&self) -> &[ModelDescriptor] {
        &self.models
    }

    /// The descriptor with this `engine_id`.
    ///
    /// # Errors
    ///
    /// [`DescriptorError::Unknown`] when there is none.
    pub fn by_engine_id(&self, engine_id: &str) -> Result<&ModelDescriptor, DescriptorError> {
        self.models
            .iter()
            .find(|m| m.engine_id == engine_id)
            .ok_or_else(|| DescriptorError::Unknown(engine_id.to_owned()))
    }

    /// The descriptor with this `catalog_id` (what the database stores).
    ///
    /// # Errors
    ///
    /// [`DescriptorError::Unknown`] when there is none.
    pub fn by_catalog_id(&self, catalog_id: &str) -> Result<&ModelDescriptor, DescriptorError> {
        self.models
            .iter()
            .find(|m| m.catalog_id == catalog_id)
            .ok_or_else(|| DescriptorError::Unknown(catalog_id.to_owned()))
    }
}

impl std::str::FromStr for Descriptors {
    type Err = DescriptorError;

    fn from_str(text: &str) -> Result<Self, Self::Err> {
        Self::from_str(text)
    }
}
