//! `engine/models/manifest.toml`: pinned model sets.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use super::{ModelsError, hex};

/// The manifest compiled into the binary.
pub const EMBEDDED: &str = include_str!("../../../../models/manifest.toml");

/// The schema version this binary reads.
pub const SCHEMA: u32 = 1;

/// The whole manifest.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    /// Schema version.
    pub schema: u32,
    /// Model sets by name.
    pub sets: BTreeMap<String, ModelSet>,
}

/// One pinned model set.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelSet {
    /// Hugging Face repository.
    pub repository: String,
    /// Commit the files are fetched at.
    pub revision: String,
    /// Directory under the models root; the files live in `<dir>/<revision>/`.
    pub dir: String,
    /// SPDX licence of the files, shown by `pull`.
    pub license: String,
    /// Whether the repository needs an access token.
    pub gated: bool,
    /// Every file of the set.
    pub files: Vec<ModelFile>,
}

/// One file with its expected size and hash.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelFile {
    /// Path inside the repository and inside the set directory.
    pub name: String,
    /// Size in bytes; 0 while the set is not locked.
    pub size: u64,
    /// Lower-case hex sha256; empty while the set is not locked.
    pub sha256: String,
}

impl Manifest {
    /// Parses and validates manifest text.
    ///
    /// # Errors
    ///
    /// [`ModelsError::Manifest`] naming the first problem.
    pub fn parse(text: &str) -> Result<Self, ModelsError> {
        let manifest: Self =
            toml::from_str(text).map_err(|e| ModelsError::Manifest(e.to_string()))?;
        manifest.validate()?;
        Ok(manifest)
    }

    /// The manifest compiled into the binary.
    ///
    /// # Errors
    ///
    /// [`ModelsError::Manifest`] when the shipped file is invalid (a test keeps it valid).
    pub fn embedded() -> Result<Self, ModelsError> {
        Self::parse(EMBEDDED)
    }

    /// A set by name.
    ///
    /// # Errors
    ///
    /// [`ModelsError::UnknownSet`].
    pub fn set(&self, name: &str) -> Result<&ModelSet, ModelsError> {
        self.sets
            .get(name)
            .ok_or_else(|| ModelsError::UnknownSet(name.to_owned()))
    }

    fn validate(&self) -> Result<(), ModelsError> {
        let bad = |m: String| Err(ModelsError::Manifest(m));
        if self.schema != SCHEMA {
            return bad(format!(
                "schema {} is not the {SCHEMA} this binary reads",
                self.schema
            ));
        }
        for (name, set) in &self.sets {
            if set.revision.len() != 40 || !set.revision.bytes().all(|b| b.is_ascii_hexdigit()) {
                return bad(format!(
                    "set `{name}`: revision must be a 40-hex commit, a branch or tag can move"
                ));
            }
            if !safe_component(&set.dir) {
                return bad(format!(
                    "set `{name}`: dir `{}` is not a plain name",
                    set.dir
                ));
            }
            if set.files.is_empty() {
                return bad(format!("set `{name}` lists no files"));
            }
            let mut seen = std::collections::BTreeSet::new();
            for file in &set.files {
                if !safe_path(&file.name) {
                    return bad(format!(
                        "set `{name}`: file name `{}` is not safe",
                        file.name
                    ));
                }
                if !seen.insert(file.name.as_str()) {
                    return bad(format!("set `{name}`: `{}` is listed twice", file.name));
                }
                let hash_ok = file.sha256.is_empty()
                    || (file.sha256.len() == 64
                        && file
                            .sha256
                            .bytes()
                            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)));
                if !hash_ok {
                    return bad(format!(
                        "set `{name}`: `{}` sha256 is not 64 lower-case hex digits",
                        file.name
                    ));
                }
                if file.sha256.is_empty() != (file.size == 0) {
                    return bad(format!(
                        "set `{name}`: `{}` has a size without a hash or a hash without a size",
                        file.name
                    ));
                }
            }
        }
        Ok(())
    }
}

impl ModelSet {
    /// True when every file carries a size and a hash.
    #[must_use]
    pub fn is_locked(&self) -> bool {
        self.files.iter().all(|f| !f.sha256.is_empty())
    }

    /// sha256 over what the set pins (repository, revision, each file's name, size and hash), so
    /// any change to the manifest entry changes it and a marker written earlier reads `stale`.
    #[must_use]
    pub fn digest(&self) -> String {
        let mut h = Sha256::new();
        h.update(format!("{}\n{}\n", self.repository, self.revision));
        for f in &self.files {
            h.update(format!("{}\t{}\t{}\n", f.name, f.size, f.sha256));
        }
        hex(&h.finalize())
    }

    /// The directory of the set under a models root.
    #[must_use]
    pub fn path_under(&self, root: &std::path::Path) -> std::path::PathBuf {
        root.join(&self.dir).join(&self.revision)
    }
}

fn safe_component(s: &str) -> bool {
    !s.is_empty() && s != "." && s != ".." && !s.contains(['/', '\\', '\0'])
}

fn safe_path(s: &str) -> bool {
    !s.is_empty() && !s.starts_with('/') && s.split('/').all(safe_component)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_shipped_manifest_is_valid_and_names_the_diar_set() {
        let m = Manifest::embedded().unwrap();
        let diar = m.set("diar").unwrap();
        assert_eq!(diar.files.len(), 9);
        assert!(m.set("nope").is_err());
    }

    /// The first file of the shipped `diar` set: its pinned size and hash, as written.
    fn first_pin() -> (String, String) {
        let m = Manifest::embedded().unwrap();
        let f = &m.set("diar").unwrap().files[0];
        (
            format!("size = {}", f.size),
            format!("sha256 = \"{}\"", f.sha256),
        )
    }

    #[test]
    fn invalid_manifests_are_refused() {
        let ok = EMBEDDED;
        let (_, hash) = first_pin();
        let upper = hash.to_uppercase().replace("SHA256", "sha256");
        for (from, to, why) in [
            ("schema = 1", "schema = 2", "schema"),
            (
                "revision = \"67f963",
                "revision = \"main#67f963",
                "revision",
            ),
            ("name = \"plda_tr.npy\"", "name = \"plda_lda.npy\"", "twice"),
            (
                "name = \"plda_mu.npy\"",
                "name = \"../plda_mu.npy\"",
                "not safe",
            ),
            ("dir = \"speakrs\"", "dir = \"a/b\"", "plain name"),
            (hash.as_str(), upper.as_str(), "lower-case hex"),
        ] {
            let text = ok.replacen(from, to, 1);
            let err = Manifest::parse(&text).unwrap_err().to_string();
            assert!(err.contains(why), "{from}: {err}");
        }
    }

    #[test]
    fn a_hash_without_a_size_is_refused() {
        let (size, _) = first_pin();
        let text = EMBEDDED.replacen(&size, "size = 0", 1);
        assert_ne!(text, EMBEDDED);
        assert!(Manifest::parse(&text).is_err());
    }

    #[test]
    fn the_digest_changes_with_any_pinned_value() {
        let m = Manifest::embedded().unwrap();
        let base = m.set("diar").unwrap().digest();
        let mut other = m.clone();
        other.sets.get_mut("diar").unwrap().files[0].size = 7;
        assert_ne!(other.set("diar").unwrap().digest(), base);
        let mut other = m;
        other.sets.get_mut("diar").unwrap().revision = "0".repeat(40);
        assert_ne!(other.set("diar").unwrap().digest(), base);
    }
}
