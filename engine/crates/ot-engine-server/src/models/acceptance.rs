//! Model licence acceptance (plan D15): a set whose manifest entry has an `[acceptance]` table is
//! neither pulled nor loaded until the operator accepted the current licence, and the acceptance
//! is recorded.
//!
//! The licence is read from the manifest, not from a list kept beside it: `file` names one file of
//! the set (the repository's licence file), and that file's pinned sha256 **is** the licence
//! version. An acceptance for another hash does not count, so a changed licence is asked again,
//! and nothing needs to be vendored next to the manifest, because the hash is already pinned and
//! `pull` refuses a file that differs.
//!
//! The record is one JSON line in `<models root>/licences/acceptances.jsonl`
//! (`ot-licence-acceptance/v1`), appended under an exclusive lock and synced. The backend imports
//! the file into its database; the engine only reads it, so a line the backend wrote (admin UI)
//! counts the same as one this binary wrote.

use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use super::ModelsError;
use super::manifest::ModelSet;

/// Directory of the log under the models root.
pub const LOG_DIR: &str = "licences";
/// File name of the log.
pub const LOG_FILE: &str = "acceptances.jsonl";
/// `schema` of every line.
pub const SCHEMA: &str = "ot-licence-acceptance/v1";
/// How many hex digits of the licence hash the non-interactive flag carries.
pub const TOKEN_HEX: usize = 12;

/// The manifest's `[sets.<name>.acceptance]` table.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Acceptance {
    /// Short stable id of the licence, as it appears in a record (`nvidia-open-model-license`).
    pub licence_id: String,
    /// A file of the set holding the licence text; its pinned sha256 is the licence version.
    pub file: String,
    /// Where the licence is published (shown to the operator).
    pub url: String,
}

impl Acceptance {
    /// Checks the table against its set; the set must pin the licence file.
    pub(super) fn validate(&self, name: &str, set: &ModelSet) -> Result<(), ModelsError> {
        let bad = |m: String| Err(ModelsError::Manifest(format!("set `{name}`: {m}")));
        if self.licence_id.is_empty()
            || !self
                .licence_id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-' || b == b'.')
        {
            return bad(format!(
                "acceptance licence_id `{}` must be lower-case letters, digits, `-` or `.`",
                self.licence_id
            ));
        }
        if !self.url.starts_with("https://") {
            return bad("acceptance url must be https://".into());
        }
        match set.files.iter().find(|f| f.name == self.file) {
            None => bad(format!(
                "acceptance file `{}` is not a file of the set",
                self.file
            )),
            Some(f) if f.sha256.is_empty() => bad(format!(
                "acceptance file `{}` is not locked: its sha256 is the licence version",
                self.file
            )),
            Some(_) => Ok(()),
        }
    }
}

impl ModelSet {
    /// The licence version of a set that needs acceptance: the pinned sha256 of its licence file.
    #[must_use]
    pub fn licence_version(&self) -> Option<&str> {
        let a = self.acceptance.as_ref()?;
        self.files
            .iter()
            .find(|f| f.name == a.file)
            .map(|f| f.sha256.as_str())
    }

    /// `<licence id>@<first 12 hex of the version>`: what `--accept-licence` must carry, so a
    /// scripted install names the exact licence text it accepts and never implies it.
    #[must_use]
    pub fn acceptance_token(&self) -> Option<String> {
        let a = self.acceptance.as_ref()?;
        let version = self.licence_version()?;
        Some(format!("{}@{}", a.licence_id, &version[..TOKEN_HEX]))
    }

    /// The licence file of a set that needs acceptance, under a models root.
    #[must_use]
    pub fn licence_path(&self, root: &Path) -> Option<PathBuf> {
        Some(self.path_under(root).join(&self.acceptance.as_ref()?.file))
    }
}

/// How the acceptance was given.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Method {
    /// Typed in `setup-opentranscribe.sh`.
    SetupScript,
    /// Typed in `scripts/download-models.sh` (or `ot-engine models pull` on a terminal).
    DownloadScript,
    /// The `--accept-licence` flag of an unattended install.
    Flag,
    /// The first-run wizard.
    FirstRunUi,
    /// The admin model settings.
    AdminUi,
}

impl Method {
    /// The value of `--method` and of `method` in a record.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::SetupScript => "setup_script",
            Self::DownloadScript => "download_script",
            Self::Flag => "flag",
            Self::FirstRunUi => "first_run_ui",
            Self::AdminUi => "admin_ui",
        }
    }
}

/// Who accepted.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AcceptedBy {
    /// `os_user` for a terminal, `app_user` for the web UI.
    pub kind: String,
    /// Login name of the operator.
    pub os_user: Option<String>,
    /// Host the operator was on.
    pub host: Option<String>,
    /// The application user's uuid (web UI only).
    pub user_uuid: Option<String>,
}

impl AcceptedBy {
    /// The operator of this process: `OT_OPERATOR` and `OT_OPERATOR_HOST` when the model-download
    /// script passes them (a one-shot container knows neither the login nor the host), else
    /// `USER` and `HOSTNAME`.
    #[must_use]
    pub fn from_env() -> Self {
        let var = |name: &str| std::env::var(name).ok().filter(|v| !v.is_empty());
        Self {
            kind: "os_user".to_owned(),
            os_user: var("OT_OPERATOR").or_else(|| var("USER")),
            host: var("OT_OPERATOR_HOST").or_else(|| var("HOSTNAME")),
            user_uuid: None,
        }
    }
}

/// One line of the log. Field order is the wire order; the backend writes the same.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Record {
    /// [`SCHEMA`].
    pub schema: String,
    /// The manifest set the acceptance is for.
    pub model_id: String,
    /// [`Acceptance::licence_id`].
    pub licence_id: String,
    /// The full licence version ([`ModelSet::licence_version`]).
    pub licence_sha256: String,
    /// UTC, RFC 3339, whole seconds.
    pub accepted_at: String,
    /// Who.
    pub accepted_by: AcceptedBy,
    /// How.
    pub method: Method,
    /// Version of the tool that wrote the line.
    pub tool_version: String,
}

impl Record {
    /// A record of `set_name`'s current licence, timestamped now; `None` for a set without an
    /// `acceptance` table, which has nothing to record.
    #[must_use]
    pub fn now(set_name: &str, set: &ModelSet, by: AcceptedBy, method: Method) -> Option<Self> {
        let a = set.acceptance.as_ref()?;
        Some(Self {
            schema: SCHEMA.to_owned(),
            model_id: set_name.to_owned(),
            licence_id: a.licence_id.clone(),
            licence_sha256: set.licence_version()?.to_owned(),
            accepted_at: chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
            accepted_by: by,
            method,
            tool_version: env!("CARGO_PKG_VERSION").to_owned(),
        })
    }
}

/// The log of a models root.
#[must_use]
pub fn log_path(root: &Path) -> PathBuf {
    root.join(LOG_DIR).join(LOG_FILE)
}

/// The valid records of the log and how many lines were skipped. A missing file is an empty log
/// (nothing accepted); a malformed line is skipped, never fatal and never counted as consent.
#[must_use]
pub fn read_log(root: &Path) -> (Vec<Record>, usize) {
    let Ok(text) = std::fs::read_to_string(log_path(root)) else {
        return (Vec::new(), 0);
    };
    let mut records = Vec::new();
    let mut skipped = 0;
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        match serde_json::from_str::<Record>(line) {
            Ok(r) if r.schema == SCHEMA => records.push(r),
            _ => skipped += 1,
        }
    }
    (records, skipped)
}

/// Whether `set_name` may be pulled and loaded: it needs no acceptance, or the log holds one for
/// the licence version the manifest pins now.
#[must_use]
pub fn is_accepted(root: &Path, set_name: &str, set: &ModelSet) -> bool {
    let Some(version) = set.licence_version() else {
        return true;
    };
    read_log(root)
        .0
        .iter()
        .any(|r| r.model_id == set_name && r.licence_sha256 == version)
}

/// Appends `record` to the log under an exclusive lock and syncs it.
///
/// # Errors
///
/// An I/O error creating, locking or writing the file.
pub fn append(root: &Path, record: &Record) -> Result<(), ModelsError> {
    let path = log_path(root);
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)
            .map_err(|e| ModelsError::io(format!("creating {}", dir.display()), e))?;
    }
    let mut line = serde_json::to_string(record)
        .map_err(|e| ModelsError::Manifest(format!("serialising the record: {e}")))?;
    line.push('\n');
    let io = |what: &str, e| ModelsError::io(format!("{what} {}", path.display()), e);
    let mut file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(|e| io("opening", e))?;
    // `File::lock` is flock(2): the backend's writer takes the same advisory lock, so two
    // appends never interleave. The lock is released when the file is closed.
    file.lock().map_err(|e| io("locking", e))?;
    file.write_all(line.as_bytes())
        .map_err(|e| io("writing", e))?;
    file.sync_all().map_err(|e| io("syncing", e))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::manifest::Manifest;

    const LICENCE: &[u8] = b"The Example Model Licence, version 1";

    fn manifest(licence_hash: &str) -> Manifest {
        Manifest::parse(&format!(
            "schema = 1\n[sets.gated]\nrepository = \"acme/gated\"\n\
             revision = \"0123456789abcdef0123456789abcdef01234567\"\ndir = \"gated\"\n\
             license = \"LicenseRef-Example\"\ngated = false\n\
             [sets.gated.acceptance]\nlicence_id = \"example-model-licence\"\nfile = \"LICENSE\"\n\
             url = \"https://example.com/licence\"\n\
             [[sets.gated.files]]\nname = \"LICENSE\"\nsize = 36\nsha256 = \"{licence_hash}\"\n\
             [[sets.gated.files]]\nname = \"w.bin\"\nsize = 0\nsha256 = \"\"\n"
        ))
        .unwrap()
    }

    fn hash(bytes: &[u8]) -> String {
        use sha2::{Digest, Sha256};
        crate::models::hex(&Sha256::digest(bytes))
    }

    fn record(m: &Manifest) -> Record {
        let by = AcceptedBy {
            kind: "os_user".into(),
            os_user: Some("ops".into()),
            host: Some("box".into()),
            user_uuid: None,
        };
        Record::now("gated", m.set("gated").unwrap(), by, Method::Flag).unwrap()
    }

    #[test]
    fn no_log_means_not_accepted_and_a_set_without_a_licence_needs_none() {
        let root = tempfile::tempdir().unwrap();
        let m = manifest(&hash(LICENCE));
        assert!(!is_accepted(root.path(), "gated", m.set("gated").unwrap()));
        let plain = Manifest::embedded().unwrap();
        assert!(is_accepted(root.path(), "diar", plain.set("diar").unwrap()));
    }

    #[test]
    fn an_acceptance_counts_only_for_the_licence_hash_the_manifest_pins_now() {
        let root = tempfile::tempdir().unwrap();
        let m = manifest(&hash(LICENCE));
        append(root.path(), &record(&m)).unwrap();
        assert!(is_accepted(root.path(), "gated", m.set("gated").unwrap()));
        // The licence changed upstream and the manifest was re-pinned: the old consent is void.
        let changed = manifest(&hash(b"The Example Model Licence, version 2"));
        assert!(!is_accepted(
            root.path(),
            "gated",
            changed.set("gated").unwrap()
        ));
    }

    #[test]
    fn a_malformed_line_is_skipped_and_counted_never_taken_as_consent() {
        let root = tempfile::tempdir().unwrap();
        let m = manifest(&hash(LICENCE));
        append(root.path(), &record(&m)).unwrap();
        let path = log_path(root.path());
        let mut text = std::fs::read_to_string(&path).unwrap();
        text.push_str("{not json\n{\"schema\":\"other/v9\"}\n\n");
        std::fs::write(&path, text).unwrap();
        let (records, skipped) = read_log(root.path());
        assert_eq!((records.len(), skipped), (1, 2));
    }

    #[test]
    fn the_line_has_the_wire_shape_the_backend_writes() {
        let root = tempfile::tempdir().unwrap();
        let m = manifest(&hash(LICENCE));
        let mut r = record(&m);
        r.accepted_at = "2026-12-05T10:00:00Z".into();
        append(root.path(), &r).unwrap();
        let line = std::fs::read_to_string(log_path(root.path())).unwrap();
        assert_eq!(
            line,
            format!(
                "{{\"schema\":\"ot-licence-acceptance/v1\",\"model_id\":\"gated\",\
                 \"licence_id\":\"example-model-licence\",\"licence_sha256\":\"{}\",\
                 \"accepted_at\":\"2026-12-05T10:00:00Z\",\"accepted_by\":{{\"kind\":\"os_user\",\
                 \"os_user\":\"ops\",\"host\":\"box\",\"user_uuid\":null}},\"method\":\"flag\",\
                 \"tool_version\":\"{}\"}}\n",
                hash(LICENCE),
                env!("CARGO_PKG_VERSION")
            )
        );
    }

    #[test]
    fn the_token_names_the_licence_and_twelve_hex_digits_of_its_version() {
        let m = manifest(&hash(LICENCE));
        let set = m.set("gated").unwrap();
        assert_eq!(
            set.acceptance_token().unwrap(),
            format!("example-model-licence@{}", &hash(LICENCE)[..12])
        );
    }

    #[test]
    fn a_table_that_names_no_locked_file_is_refused() {
        for (from, to, why) in [
            ("file = \"LICENSE\"", "file = \"missing\"", "not a file"),
            ("url = \"https://", "url = \"http://", "https://"),
            (
                "licence_id = \"example",
                "licence_id = \"Example",
                "lower-case",
            ),
        ] {
            let text = format!(
                "schema = 1\n[sets.gated]\nrepository = \"a/b\"\n\
                 revision = \"0123456789abcdef0123456789abcdef01234567\"\ndir = \"g\"\n\
                 license = \"x\"\ngated = false\n[sets.gated.acceptance]\n\
                 licence_id = \"example\"\nfile = \"LICENSE\"\nurl = \"https://e.com\"\n\
                 [[sets.gated.files]]\nname = \"LICENSE\"\nsize = 1\nsha256 = \"{}\"\n",
                hash(LICENCE)
            )
            .replacen(from, to, 1);
            let err = Manifest::parse(&text).unwrap_err().to_string();
            assert!(err.contains(why), "{from}: {err}");
        }
        let unlocked = "schema = 1\n[sets.gated]\nrepository = \"a/b\"\n\
            revision = \"0123456789abcdef0123456789abcdef01234567\"\ndir = \"g\"\nlicense = \"x\"\n\
            gated = false\n[sets.gated.acceptance]\nlicence_id = \"e\"\nfile = \"LICENSE\"\n\
            url = \"https://e.com\"\n[[sets.gated.files]]\nname = \"LICENSE\"\nsize = 0\nsha256 = \"\"\n";
        let err = Manifest::parse(unlocked).unwrap_err().to_string();
        assert!(err.contains("not locked"), "{err}");
    }
}
