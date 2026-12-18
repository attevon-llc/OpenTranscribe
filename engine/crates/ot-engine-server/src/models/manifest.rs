//! `engine/models/manifest.toml`: pinned model sets.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use super::acceptance::Acceptance;
use super::{ModelsError, hex};

/// The manifest compiled into the binary.
pub const EMBEDDED: &str = include_str!("../../../../models/manifest.toml");

/// The schema version this binary reads.
pub(crate) const SCHEMA: u32 = 1;

/// The whole manifest.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    /// Schema version.
    pub schema: u32,
    /// Model sets by name.
    pub sets: BTreeMap<String, ModelSet>,
}

/// Where a set's files are downloaded from.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    /// The Hugging Face Hub: `<endpoint>/<repository>/resolve/<revision>/<name>`, the revision a
    /// 40-hex commit.
    #[default]
    Hub,
    /// Each file's own `url` (an upstream release asset, e.g. a spaCy model wheel on GitHub).
    /// A URL can be re-pointed, so such a set is pinned by its hashes: it must be locked.
    Url,
}

/// One pinned model set.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelSet {
    /// Where the files come from (default: the Hub).
    #[serde(default, skip_serializing_if = "is_hub")]
    pub source: Source,
    /// Hugging Face repository, or for a URL set the upstream project it is published by.
    pub repository: String,
    /// Commit the files are fetched at (a Hub set), or the upstream release (a URL set).
    pub revision: String,
    /// Directory under the models root; the files live in `<dir>/<revision>/`.
    pub dir: String,
    /// SPDX licence of the files, shown by `pull`.
    pub license: String,
    /// Whether the repository needs an access token.
    pub gated: bool,
    /// Whether a default install leaves the set out: `models list` does not name it, `models list
    /// --optional` does, and provisioning pulls it only when the operator asks for it. For a model
    /// the catalog does not offer yet. A set with an `acceptance` table is already optional (it
    /// needs the licence accepted first), so it never sets this too.
    #[serde(default, skip_serializing_if = "is_false")]
    pub optional: bool,
    /// The licence the operator must accept before the set is pulled or loaded. A set
    /// with this table is optional: `models list` leaves it out until it is asked for.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub acceptance: Option<Acceptance>,
    /// Every file of the set.
    pub files: Vec<ModelFile>,
    /// Files made from the pulled ones at provisioning, where the runtime cannot read what
    /// upstream publishes (download the original, convert locally): pinned like the
    /// pulled files, never downloaded.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub converted: Vec<ConvertedFile>,
}

/// A file `ot-engine models convert` makes from pulled files of its set.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ConvertedFile {
    /// Path inside the set directory.
    pub name: String,
    /// The pulled files it is made from.
    pub from: Vec<String>,
    /// The conversion (`PICKLE_TO_SAFETENSORS`, `ZIP_MEMBER`, or one of [`super::nemo`]'s).
    pub kind: String,
    /// Size in bytes.
    pub size: u64,
    /// Lower-case hex sha256 of the converted bytes.
    pub sha256: String,
}

/// A PyTorch pickle of tensors to safetensors.
pub(crate) const PICKLE_TO_SAFETENSORS: &str = "pickle-to-safetensors";

/// The member of the same name inside the one zip it is made from, written out as stored (NLTK
/// publishes its Punkt models only as `punkt_tab.zip`).
pub(crate) const ZIP_MEMBER: &str = "zip-member";

/// The command that writes a set's converted files.
#[must_use]
pub(crate) fn convert_command(set: &str) -> String {
    format!("ot-engine models convert --set {set}")
}

/// One file with its expected size and hash.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ModelFile {
    /// Path inside the repository and inside the set directory.
    pub name: String,
    /// Download address of a URL set's file (`https://` only); absent for a Hub set.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
    /// A Hub set's file published by another repository (a fine-tune's base model, for the
    /// tokenizer.json the fine-tune does not publish), fetched from it at [`Self::revision`].
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repository: Option<String>,
    /// The 40-hex commit of [`Self::repository`] the file is fetched at.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub revision: Option<String>,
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
            let hub = set.source == Source::Hub;
            if hub && !is_commit(&set.revision) {
                return bad(format!(
                    "set `{name}`: revision must be a 40-hex commit, a branch or tag can move"
                ));
            }
            if !hub && !safe_component(&set.revision) {
                return bad(format!(
                    "set `{name}`: revision `{}` is not a plain name",
                    set.revision
                ));
            }
            if !hub && !set.is_locked() {
                return bad(format!(
                    "set `{name}`: a URL set must pin every file's size and sha256, a URL can \
                     be re-pointed"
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
            validate_converted(name, set)?;
            if let Some(acceptance) = &set.acceptance {
                if set.optional {
                    return bad(format!(
                        "set `{name}`: a set with an acceptance table is already optional"
                    ));
                }
                acceptance.validate(name, set)?;
            }
            let mut seen = std::collections::BTreeSet::new();
            for file in &set.files {
                validate_other_repository(name, hub, file)?;
                if !safe_path(&file.name) {
                    return bad(format!(
                        "set `{name}`: file name `{}` is not safe",
                        file.name
                    ));
                }
                match (&file.url, hub) {
                    (Some(_), true) => {
                        return bad(format!(
                            "set `{name}`: `{}` has a url, but the set is fetched from the Hub",
                            file.name
                        ));
                    }
                    (None, false) => {
                        return bad(format!("set `{name}`: `{}` has no url", file.name));
                    }
                    (Some(url), false) if !url.starts_with("https://") => {
                        return bad(format!(
                            "set `{name}`: `{}` url must be https://",
                            file.name
                        ));
                    }
                    _ => {}
                }
                if !seen.insert(file.name.as_str()) {
                    return bad(format!("set `{name}`: `{}` is listed twice", file.name));
                }
                let hash_ok = file.sha256.is_empty() || is_sha256(&file.sha256);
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
            if let Some(url) = &f.url {
                h.update(format!("url\t{url}\n"));
            }
            if let (Some(repo), Some(rev)) = (&f.repository, &f.revision) {
                h.update(format!("from\t{repo}@{rev}\n"));
            }
        }
        if let Some(a) = &self.acceptance {
            h.update(format!("acceptance\t{}\t{}\n", a.licence_id, a.file));
        }
        for c in &self.converted {
            h.update(format!(
                "converted\t{}\t{}\t{}\t{}\t{}\n",
                c.name,
                c.from.join(","),
                c.kind,
                c.size,
                c.sha256
            ));
        }
        hex(&h.finalize())
    }

    /// The directory of the set under a models root.
    #[must_use]
    pub fn path_under(&self, root: &std::path::Path) -> std::path::PathBuf {
        root.join(&self.dir).join(&self.revision)
    }
}

/// A file fetched from another Hub repository: only in a Hub set, with both a repository and a
/// 40-hex revision, and pinned (the repository is not the set's, so only the hash ties it to
/// what was checked).
fn validate_other_repository(name: &str, hub: bool, file: &ModelFile) -> Result<(), ModelsError> {
    let bad = |m: String| Err(ModelsError::Manifest(m));
    match (&file.repository, &file.revision) {
        (None, None) => Ok(()),
        (Some(repo), Some(rev)) => {
            if !hub {
                return bad(format!(
                    "set `{name}`: `{}` names a repository, but the set is fetched by url",
                    file.name
                ));
            }
            if !is_commit(rev) {
                return bad(format!(
                    "set `{name}`: `{}` revision must be a 40-hex commit, a branch or tag can move",
                    file.name
                ));
            }
            let parts: Vec<&str> = repo.split('/').collect();
            if parts.len() != 2 || !parts.iter().all(|p| safe_component(p)) {
                return bad(format!(
                    "set `{name}`: `{}` repository `{repo}` is not `<owner>/<name>`",
                    file.name
                ));
            }
            if file.sha256.is_empty() {
                return bad(format!(
                    "set `{name}`: `{}` comes from another repository and must pin its size and \
                     sha256",
                    file.name
                ));
            }
            Ok(())
        }
        _ => bad(format!(
            "set `{name}`: `{}` needs both a repository and a revision",
            file.name
        )),
    }
}

fn is_commit(s: &str) -> bool {
    s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

/// A set's converted files: safe names, pinned, made from pulled files of the set, each named
/// once and never a pulled file's name.
fn validate_converted(name: &str, set: &ModelSet) -> Result<(), ModelsError> {
    let bad = |m: String| Err(ModelsError::Manifest(m));
    let mut seen = std::collections::BTreeSet::new();
    for c in &set.converted {
        // A converted file is always pinned; an empty one (a Punkt table with no rows) is pinned
        // by the hash of no bytes.
        let pinned = is_sha256(&c.sha256) && (c.size > 0 || c.sha256 == EMPTY_SHA256);
        if !safe_path(&c.name) || !pinned {
            return bad(format!(
                "set `{name}`: converted `{}` needs a safe name, a size and a sha256",
                c.name
            ));
        }
        if ![
            PICKLE_TO_SAFETENSORS,
            ZIP_MEMBER,
            super::nemo::STREAMING_WEIGHTS,
            super::nemo::STREAMING_VOCAB,
            super::nemo::TDT_WEIGHTS,
            super::nemo::TDT_VOCAB,
        ]
        .contains(&c.kind.as_str())
        {
            return bad(format!(
                "set `{name}`: converted `{}` has unknown kind `{}`",
                c.name, c.kind
            ));
        }
        if c.from.is_empty()
            || c.from
                .iter()
                .any(|f| !set.files.iter().any(|p| &p.name == f))
        {
            return bad(format!(
                "set `{name}`: converted `{}` must be made from files of the set",
                c.name
            ));
        }
        if !seen.insert(c.name.as_str()) || set.files.iter().any(|f| f.name == c.name) {
            return bad(format!("set `{name}`: `{}` is listed twice", c.name));
        }
    }
    Ok(())
}

/// sha256 of zero bytes.
const EMPTY_SHA256: &str = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

fn is_sha256(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn is_hub(source: &Source) -> bool {
    *source == Source::Hub
}

// serde's `skip_serializing_if` takes a function of a reference.
#[expect(
    clippy::trivially_copy_pass_by_ref,
    reason = "the signature serde's skip_serializing_if requires"
)]
fn is_false(flag: &bool) -> bool {
    !*flag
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
    fn the_spacy_set_is_the_pinned_wheel_by_url() {
        let m = Manifest::embedded().unwrap();
        let spacy = m.set("spacy").unwrap();
        assert_eq!(spacy.source, Source::Url);
        assert!(spacy.is_locked());
        let [wheel] = spacy.files.as_slice() else {
            panic!("one file")
        };
        assert_eq!(wheel.name, "en_core_web_sm-3.8.0-py3-none-any.whl");
        assert_eq!(
            wheel.url.as_deref(),
            Some(
                "https://github.com/explosion/spacy-models/releases/download/\
                 en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
            )
        );
        assert_eq!(m.set("diar").unwrap().source, Source::Hub);
    }

    #[test]
    fn url_sets_are_validated() {
        let wheel = "\nsize = 12806118\nsha256 = \"1932";
        for (from, to, why) in [
            (wheel, "\nsize = 0\nsha256 = \"\"\n#", "must pin"),
            (
                "url = \"https://github",
                "url = \"http://github",
                "https://",
            ),
            (
                "url = \"https://github",
                "#url = \"https://github",
                "has no url",
            ),
            (
                "revision = \"en_core_web_sm-3.8.0\"",
                "revision = \"../x\"",
                "not a plain name",
            ),
            (
                "name = \"plda_lda.npy\"",
                "name = \"plda_lda.npy\"\nurl = \"https://example.com/a\"",
                "fetched from the Hub",
            ),
        ] {
            let text = EMBEDDED.replacen(from, to, 1);
            assert_ne!(text, EMBEDDED, "{from}");
            let err = Manifest::parse(&text).unwrap_err().to_string();
            assert!(err.contains(why), "{from}: {err}");
        }
    }

    /// A file fetched from another Hub repository (the base model's tokenizer) names a
    /// 40-hex commit of it, is pinned by size and hash, and is only allowed in a Hub set.
    #[test]
    fn a_file_from_another_repository_is_validated() {
        let from = "revision = \"86b5e0934494bd15c9632b12f734a8a67f723594\"";
        for (to, why) in [
            ("revision = \"main\"", "40-hex commit"),
            ("#", "both a repository and a revision"),
        ] {
            let text = EMBEDDED.replacen(from, to, 1);
            assert_ne!(text, EMBEDDED, "{to}");
            let err = Manifest::parse(&text).unwrap_err().to_string();
            assert!(err.contains(why), "{to}: {err}");
        }
        let m = Manifest::embedded().unwrap();
        let set = m.set("toxicity-en").unwrap();
        let base = set.digest();
        let mut other = set.clone();
        for f in &mut other.files {
            if f.repository.is_some() {
                f.revision = Some("0".repeat(40));
            }
        }
        assert_ne!(
            other.digest(),
            base,
            "the other repository's pin is part of the digest"
        );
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
