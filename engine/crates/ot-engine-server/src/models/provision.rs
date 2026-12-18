//! `verify`, `lock` and the serve-time read of the provisioning marker.
//!
//! `verify` re-hashes every file of a set against the manifest and writes
//! `<models root>/engine-provision.json`. The serving process does not re-hash: [`evaluate`]
//! reads the marker, compares its digest of the manifest entry, and checks that each file is
//! still there with the recorded size. The four states are the ones `/healthz` reports as
//! `models_state`; every reason names the command that fixes it.

use std::collections::BTreeMap;
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use super::acceptance;
use super::manifest::Manifest;
use super::{ModelsError, hex};

/// File name of the marker, directly under the models root.
pub const MARKER: &str = "engine-provision.json";

const READ_CHUNK: usize = 1 << 20;

/// What `verify` wrote for the sets it checked.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Marker {
    /// Marker schema.
    pub schema: u32,
    /// Verified sets by name.
    pub sets: BTreeMap<String, Verified>,
}

/// One verified set.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Verified {
    /// Revision that was verified.
    pub revision: String,
    /// [`ModelSet::digest`](super::manifest::ModelSet::digest) at verification time.
    pub manifest_digest: String,
    /// Seconds since the Unix epoch.
    pub verified_at: u64,
    /// Hash of every file, by name.
    pub files: BTreeMap<String, String>,
}

/// Provisioning state of a set, as `/healthz` reports it (`models_state`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    /// Marker, manifest and files agree.
    Verified,
    /// The manifest entry changed since the marker was written.
    Stale,
    /// No marker: nothing was ever verified here.
    Unverified,
    /// A file is missing, the wrong size, or the marker is unreadable.
    Failed,
}

impl State {
    /// The value of `models_state`.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Verified => "verified",
            Self::Stale => "stale",
            Self::Unverified => "unverified",
            Self::Failed => "failed",
        }
    }
}

/// A state and why.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Status {
    /// The state.
    pub state: State,
    /// Empty when verified; otherwise a reason that names the command to run.
    pub reason: String,
}

fn status(state: State, reason: impl Into<String>) -> Status {
    Status {
        state,
        reason: reason.into(),
    }
}

/// Size and lower-case hex sha256 of a file.
///
/// # Errors
///
/// The I/O error of opening or reading it.
pub(crate) fn file_digest(path: &Path) -> std::io::Result<(u64, String)> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0_u8; READ_CHUNK];
    let mut size = 0_u64;
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
        size += n as u64;
    }
    Ok((size, hex(&hasher.finalize())))
}

/// The marker under `root`, if there is one.
///
/// # Errors
///
/// [`ModelsError::Io`] for an unreadable or malformed marker; a missing marker is `Ok(None)`.
pub(crate) fn read_marker(root: &Path) -> Result<Option<Marker>, ModelsError> {
    let path = root.join(MARKER);
    match std::fs::read_to_string(&path) {
        Ok(text) => serde_json::from_str(&text).map(Some).map_err(|e| {
            ModelsError::io(
                format!("{} is not a valid marker", path.display()),
                std::io::Error::new(std::io::ErrorKind::InvalidData, e),
            )
        }),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(ModelsError::io(format!("reading {}", path.display()), e)),
    }
}

/// The cheap check the serving process does at start.
#[must_use]
pub fn evaluate(root: &Path, manifest: &Manifest, set_name: &str) -> Status {
    let Ok(set) = manifest.set(set_name) else {
        return status(
            State::Failed,
            format!("the manifest has no model set `{set_name}`"),
        );
    };
    if !acceptance::is_accepted(root, set_name, set) {
        let why =
            ModelsError::not_accepted(set_name, set).map_or_else(String::new, |e| e.to_string());
        return status(State::Failed, why);
    }
    let marker = match read_marker(root) {
        Ok(Some(m)) => m,
        Ok(None) => {
            return status(
                State::Unverified,
                format!(
                    "no {MARKER} under {}; run `ot-engine models verify --set {set_name}`",
                    root.display()
                ),
            );
        }
        Err(e) => {
            return status(
                State::Failed,
                format!("{e}; run `ot-engine models verify --set {set_name}`"),
            );
        }
    };
    let Some(verified) = marker.sets.get(set_name) else {
        return status(
            State::Unverified,
            format!(
                "set `{set_name}` was never verified here; run `ot-engine models verify --set {set_name}`"
            ),
        );
    };
    if verified.manifest_digest != set.digest() || verified.revision != set.revision {
        return status(
            State::Stale,
            format!(
                "the manifest entry for `{set_name}` changed since it was verified; run \
                 `ot-engine models pull --set {set_name}` then `ot-engine models verify --set {set_name}`"
            ),
        );
    }
    let dir = set.path_under(root);
    for c in &set.converted {
        let path = dir.join(&c.name);
        if !std::fs::metadata(&path).is_ok_and(|m| m.is_file() && m.len() == c.size) {
            return status(
                State::Failed,
                format!(
                    "{} is missing or not the pinned conversion; run `{}` then `verify`",
                    path.display(),
                    super::manifest::convert_command(set_name)
                ),
            );
        }
    }
    for file in &set.files {
        let path = dir.join(&file.name);
        match std::fs::metadata(&path) {
            Ok(m) if m.is_file() && m.len() == file.size => {}
            Ok(_) => {
                return status(
                    State::Failed,
                    format!(
                        "{} is not the size the manifest pins; run `ot-engine models pull --set {set_name}` then `verify`",
                        path.display()
                    ),
                );
            }
            Err(_) => {
                return status(
                    State::Failed,
                    format!(
                        "{} is missing; run `ot-engine models pull --set {set_name}` then `verify`",
                        path.display()
                    ),
                );
            }
        }
    }
    status(State::Verified, "")
}

/// Re-hashes every file of `set_name` against the manifest and writes the marker.
///
/// # Errors
///
/// [`ModelsError::NotLocked`] for a set without hashes, [`ModelsError::Missing`] or
/// [`ModelsError::Mismatch`] for the first file that is absent or differs, or an I/O error.
pub fn verify(root: &Path, manifest: &Manifest, set_name: &str) -> Result<Verified, ModelsError> {
    let set = manifest.set(set_name)?;
    if !set.is_locked() {
        return Err(ModelsError::NotLocked(set_name.to_owned()));
    }
    if !acceptance::is_accepted(root, set_name, set)
        && let Some(e) = ModelsError::not_accepted(set_name, set)
    {
        return Err(e);
    }
    let dir = set.path_under(root);
    let mut files = BTreeMap::new();
    for file in &set.files {
        let path = dir.join(&file.name);
        let (size, sha) = match file_digest(&path) {
            Ok(d) => d,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                return Err(ModelsError::Missing {
                    path,
                    set: set_name.to_owned(),
                });
            }
            Err(e) => return Err(ModelsError::io(format!("reading {}", path.display()), e)),
        };
        if size != file.size {
            return Err(ModelsError::Mismatch {
                file: file.name.clone(),
                what: format!("is {size} bytes, the manifest pins {}", file.size),
            });
        }
        if sha != file.sha256 {
            return Err(ModelsError::Mismatch {
                file: file.name.clone(),
                what: format!("sha256 is {sha}, the manifest pins {}", file.sha256),
            });
        }
        files.insert(file.name.clone(), sha);
    }
    for c in &set.converted {
        let path = dir.join(&c.name);
        let not = |what: String| ModelsError::NotConverted {
            path: path.clone(),
            set: set_name.to_owned(),
            what,
        };
        let (size, sha) = match file_digest(&path) {
            Ok(d) => d,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                return Err(not("is missing".into()));
            }
            Err(e) => return Err(ModelsError::io(format!("reading {}", path.display()), e)),
        };
        if size != c.size || sha != c.sha256 {
            return Err(not(format!(
                "is {size} bytes with sha256 {sha}, the manifest pins {} bytes with {}",
                c.size, c.sha256
            )));
        }
        files.insert(c.name.clone(), sha);
    }
    let verified = Verified {
        revision: set.revision.clone(),
        manifest_digest: set.digest(),
        verified_at: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.as_secs()),
        files,
    };
    let mut marker = read_marker(root).ok().flatten().unwrap_or_default();
    marker.schema = 1;
    marker.sets.insert(set_name.to_owned(), verified.clone());
    write_marker(root, &marker)?;
    Ok(verified)
}

/// Drops `set_name` from the marker, so the set reads `unverified` until it is verified again.
///
/// # Errors
///
/// An unreadable marker, or an I/O error writing it.
pub(crate) fn forget(root: &Path, set_name: &str) -> Result<(), ModelsError> {
    let Some(mut marker) = read_marker(root)? else {
        return Ok(());
    };
    if marker.sets.remove(set_name).is_none() {
        return Ok(());
    }
    write_marker(root, &marker)
}

fn write_marker(root: &Path, marker: &Marker) -> Result<(), ModelsError> {
    let path = root.join(MARKER);
    let tmp: PathBuf = root.join(format!("{MARKER}.tmp"));
    let text = serde_json::to_string_pretty(marker)
        .map_err(|e| ModelsError::Manifest(format!("serialising the marker: {e}")))?;
    std::fs::write(&tmp, text + "\n")
        .map_err(|e| ModelsError::io(format!("writing {}", tmp.display()), e))?;
    std::fs::rename(&tmp, &path)
        .map_err(|e| ModelsError::io(format!("replacing {}", path.display()), e))
}

/// The manifest text with the size and sha256 of every file of `set_name` taken from disk. The
/// rest of the text (comments, order) is kept as it was.
///
/// # Errors
///
/// [`ModelsError::Missing`] when a file of the set is not on disk, or a manifest error.
pub fn lock(root: &Path, manifest_text: &str, set_name: &str) -> Result<String, ModelsError> {
    let manifest = Manifest::parse(manifest_text)?;
    let set = manifest.set(set_name)?;
    let dir = set.path_under(root);
    let mut doc: toml_edit::DocumentMut = manifest_text
        .parse()
        .map_err(|e: toml_edit::TomlError| ModelsError::Manifest(e.to_string()))?;
    let files = doc
        .get_mut("sets")
        .and_then(|s| s.get_mut(set_name))
        .and_then(|s| s.get_mut("files"))
        .and_then(toml_edit::Item::as_array_of_tables_mut)
        .ok_or_else(|| ModelsError::Manifest(format!("set `{set_name}` has no [[files]]")))?;
    for (entry, file) in files.iter_mut().zip(&set.files) {
        let path = dir.join(&file.name);
        let (size, sha) = file_digest(&path).map_err(|e| {
            if e.kind() == std::io::ErrorKind::NotFound {
                ModelsError::Missing {
                    path: path.clone(),
                    set: set_name.to_owned(),
                }
            } else {
                ModelsError::io(format!("reading {}", path.display()), e)
            }
        })?;
        entry["size"] = toml_edit::value(i64::try_from(size).unwrap_or(i64::MAX));
        entry["sha256"] = toml_edit::value(sha);
    }
    let text = doc.to_string();
    Manifest::parse(&text)?;
    Ok(text)
}

/// Whether a set is present: for `pull`, which skips a file that already matches.
#[must_use]
pub(crate) fn file_matches(path: &Path, expected_size: u64, expected_sha: &str) -> bool {
    !expected_sha.is_empty()
        && file_digest(path).is_ok_and(|(s, h)| s == expected_size && h == expected_sha)
}

/// The model set the engine's `models.speakrs-community1.dir` points at.
pub(crate) const SERVED_SET: &str = "diar";
/// The model set the engine's `models.gender.dir` points at.
#[cfg(all(feature = "gender", any(test, feature = "diar-backend")))]
pub(crate) const GENDER_SET: &str = "gender";

/// The state the serving process reports at start for the directory configured under `key`
/// for model set `set_name`.
///
/// `dir` must be `<models root>/<set dir>/<revision>` of the embedded manifest's set, so a
/// configuration that points anywhere else, or at another revision than the one pinned, reads
/// `failed` with the reason, instead of loading files nobody verified. The cheap check
/// [`evaluate`] does then runs against the models root above it.
#[must_use]
pub(crate) fn serve_status(set_name: &str, key: &str, dir: &Path) -> Status {
    let manifest = match Manifest::embedded() {
        Ok(m) => m,
        Err(e) => return status(State::Failed, e.to_string()),
    };
    let Ok(set) = manifest.set(set_name) else {
        return status(
            State::Failed,
            format!("the manifest has no set `{set_name}`"),
        );
    };
    let tail = Path::new(&set.dir).join(&set.revision);
    let root = dir
        .ancestors()
        .nth(2)
        .filter(|_| dir.ends_with(&tail))
        .map(Path::to_path_buf);
    match root {
        Some(root) => evaluate(&root, &manifest, set_name),
        None => status(
            State::Failed,
            format!(
                "{key} is {} but the manifest pins <models root>/{}; \
                 set the directory `ot-engine models pull --set {set_name}` fills",
                dir.display(),
                tail.display()
            ),
        ),
    }
}

/// Sets provisioned on disk for the tests of other modules.
#[cfg(test)]
pub(crate) mod test_support {
    use std::path::Path;

    use crate::models::acceptance;
    use crate::models::manifest::Manifest;
    use crate::models::provision;

    /// Makes `set` provisioned under `root` as `pull`, `convert` and `verify` leave it: its licence
    /// accepted (when it has one), every pinned file at its size (sparse) and the marker naming the set's digest.
    pub(crate) fn provisioned_for_test(root: &Path, set: &str) {
        let manifest = Manifest::embedded().unwrap();
        let pinned = manifest.set(set).unwrap();
        // A set with no licence to accept has no record to write.
        if let Some(record) = acceptance::Record::now(
            set,
            pinned,
            acceptance::AcceptedBy::from_env(),
            acceptance::Method::Flag,
        ) {
            acceptance::append(root, &record).unwrap();
        }
        let dir = pinned.path_under(root);
        std::fs::create_dir_all(&dir).unwrap();
        let sizes = pinned.files.iter().map(|f| (&f.name, f.size));
        for (name, size) in sizes.chain(pinned.converted.iter().map(|c| (&c.name, c.size))) {
            std::fs::File::create(dir.join(name))
                .unwrap()
                .set_len(size)
                .unwrap();
        }
        let mut marker = provision::read_marker(root).unwrap().unwrap_or_default();
        marker.schema = 1;
        marker.sets.insert(
            set.to_owned(),
            provision::Verified {
                revision: pinned.revision.clone(),
                manifest_digest: pinned.digest(),
                verified_at: 0,
                files: std::collections::BTreeMap::new(),
            },
        );
        std::fs::write(
            root.join(provision::MARKER),
            serde_json::to_string(&marker).unwrap(),
        )
        .unwrap();
    }
}
