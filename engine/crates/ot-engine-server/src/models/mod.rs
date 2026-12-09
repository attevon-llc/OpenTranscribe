//! Pinned model provisioning: the manifest of repositories, revisions and hashes, the
//! one download path, and the marker the serving process reads at start.
//!
//! - [`acceptance`]: the licence a set's manifest entry asks the operator to accept, and the log
//!   that records it.
//! - [`manifest`]: `engine/models/manifest.toml`, compiled in, parsed strictly.
//! - [`pull`]: `ot-engine models pull`, the only code of the engine that touches the network. It
//!   runs from the model-download step in a one-shot container, and in the serving process only
//!   for an install an administrator starts ([`install`]).
//! - [`install`]: one set installed from the admin surface as a background job: pull, convert,
//!   export, verify, the steps `scripts/download-models.sh` runs, through the same functions.
//! - `export` (feature `whisper-cpu`): `ot-engine models export-whisper`, a pulled Whisper set
//!   converted into the native runtime's layout.
//! - [`convert`]: `ot-engine models convert`, the files a set makes at provisioning from pulled
//!   ones (a PyTorch pickle to safetensors), written only as the manifest's pinned bytes.
//! - [`nemo`]: a NeMo streaming checkpoint in scriptrs' native layout, one of those conversions.
//! - [`precision`]: the weight precision an administrator chose per native Whisper model.
//! - [`provision`]: `verify` (re-hash, write `engine-provision.json`) and [`provision::evaluate`],
//!   the cheap read the serving process does at start.

pub mod acceptance;
pub mod convert;
#[cfg(feature = "whisper-cpu")]
pub mod export;
pub mod install;
pub mod manifest;
pub mod nemo;
pub mod precision;
pub mod provision;
pub mod pull;

use std::path::PathBuf;

/// What can go wrong provisioning a model set.
#[derive(Debug, thiserror::Error)]
pub enum ModelsError {
    /// The manifest is malformed or inconsistent.
    #[error("manifest: {0}")]
    Manifest(String),
    /// The named set is not in the manifest.
    #[error("no model set named `{0}` in the manifest")]
    UnknownSet(String),
    /// The set has no hashes yet, so nothing can be verified against it.
    #[error(
        "the manifest does not lock set `{0}` yet (size 0, empty sha256); pull it, then run \
         `ot-engine models lock --set {0}` and commit the result"
    )]
    NotLocked(String),
    /// A file differs from the manifest.
    #[error("{file}: {what}")]
    Mismatch {
        /// File name in the set.
        file: String,
        /// What differs.
        what: String,
    },
    /// A conversion failed after its sources verified, or produced bytes the manifest does not pin.
    #[error("convert: {0}")]
    Convert(String),
    /// A file the set needs is not on disk.
    #[error("{} is missing; run `ot-engine models pull --set {set}`", path.display())]
    Missing {
        /// The path.
        path: PathBuf,
        /// The set.
        set: String,
    },
    /// The set's licence has no acceptance on record for the version the manifest pins.
    #[error(
        "set `{set}` needs its licence accepted ({licence}, {url}); run `ot-engine models pull \
         --set {set} --accept-licence {token}` after reading it"
    )]
    LicenceNotAccepted {
        /// The set.
        set: String,
        /// The licence id.
        licence: String,
        /// Where the licence is published.
        url: String,
        /// The value `--accept-licence` takes for the current version.
        token: String,
    },
    /// An install was stopped by the administrator who started it.
    #[error("cancelled")]
    Cancelled,
    /// A download failed.
    #[error("download of {url}: {message}")]
    Download {
        /// The URL.
        url: String,
        /// Why.
        message: String,
    },
    /// A Whisper export failed after its sources verified.
    #[error("export: {0}")]
    Export(String),
    /// A file the set makes at provisioning is absent or not the pinned conversion.
    #[error("{}: {what}; run `{}`", path.display(), manifest::convert_command(set))]
    NotConverted {
        /// The path.
        path: PathBuf,
        /// The set.
        set: String,
        /// What is wrong.
        what: String,
    },
    /// An I/O error.
    #[error("{context}: {source}")]
    Io {
        /// What was being done.
        context: String,
        /// The error.
        source: std::io::Error,
    },
}

impl ModelsError {
    /// An I/O error with what was being done.
    #[must_use]
    pub fn io(context: impl Into<String>, source: std::io::Error) -> Self {
        Self::Io {
            context: context.into(),
            source,
        }
    }
}

impl ModelsError {
    /// [`ModelsError::LicenceNotAccepted`] for `set`, which must carry an `acceptance` table.
    #[must_use]
    pub fn not_accepted(name: &str, set: &manifest::ModelSet) -> Option<Self> {
        let a = set.acceptance.as_ref()?;
        Some(Self::LicenceNotAccepted {
            set: name.to_owned(),
            licence: a.licence_id.clone(),
            url: a.url.clone(),
            token: set.acceptance_token()?,
        })
    }
}

/// Lower-case hex of `bytes`.
#[must_use]
pub fn hex(bytes: &[u8]) -> String {
    bytes
        .iter()
        .fold(String::with_capacity(bytes.len() * 2), |mut out, b| {
            out.push_str(&format!("{b:02x}"));
            out
        })
}
