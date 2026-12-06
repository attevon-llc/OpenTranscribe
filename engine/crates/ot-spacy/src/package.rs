//! The original `en_core_web_sm` 3.8.0 package, read natively (plan §4.2 item 1).
//!
//! A package is the directory spaCy's `to_disk` writes (`<site-packages>/en_core_web_sm/
//! en_core_web_sm-3.8.0/`) or the pinned wheel that holds it. Formats, as spaCy writes them:
//! `meta.json`, every `cfg` and `vocab/vectors.cfg` are JSON; `config.cfg` is thinc's config
//! ([`Config`]); `tokenizer`, `vocab/lookups.bin`, `vocab/key2row`, `*/model`, `*/moves`,
//! `attribute_ruler/patterns` and `lemmatizer/lookups/lookups.bin` are msgpack (`srsly`, with
//! msgpack-numpy's extension type for arrays); `vocab/vectors` is a `.npy` file (empty in this
//! model); `vocab/strings.json` is a JSON list. The tokenizer and the vocabulary tables are
//! parsed here; the components' bytes are handed to their readers ([`Package::component`]).

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};

use serde::Deserialize;
use serde::de::IgnoredAny;

use crate::Error;
use crate::config::Config;
use crate::lexeme::Vocab;
use crate::strings::StringStore;

/// The only model this crate reproduces (plan §4.4, scope).
pub const MODEL: (&str, &str, &str) = ("en", "core_web_sm", "3.8.0");

/// `ORTH` and `NORM`, the only attributes a tokenizer exception may set
/// (`Tokenizer._validate_special_case`, `tokenizer.pyx:573-589`).
const ORTH: u64 = 65;
const NORM: u64 = 67;

/// The fields of `meta.json` the pipeline needs.
#[derive(Debug, Clone, Deserialize)]
pub struct Meta {
    /// Language code.
    pub lang: String,
    /// Package name without the language prefix.
    pub name: String,
    /// Package version.
    pub version: String,
    /// The spaCy version range it was trained for.
    pub spacy_version: String,
    /// Enabled components, in order.
    pub pipeline: Vec<String>,
    /// Every component, enabled or not.
    pub components: Vec<String>,
    /// Disabled components.
    pub disabled: Vec<String>,
}

/// One tokenizer exception token: its text and, if the rule sets one, its NORM.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SpecialToken {
    /// `ORTH`.
    pub orth: String,
    /// `NORM`, when the exception overrides the lexeme's.
    pub norm: Option<String>,
}

/// The `tokenizer` file: Python `re` sources and the special cases.
#[derive(Debug, Clone)]
pub struct TokenizerData {
    /// `prefix_search` pattern.
    pub prefix_search: Option<String>,
    /// `suffix_search` pattern.
    pub suffix_search: Option<String>,
    /// `infix_finditer` pattern.
    pub infix_finditer: Option<String>,
    /// `token_match` pattern.
    pub token_match: Option<String>,
    /// `url_match` pattern.
    pub url_match: Option<String>,
    /// Exceptions: the chunk and the tokens it becomes (sorted, as `_load_special_cases` adds them).
    pub exceptions: BTreeMap<String, Vec<SpecialToken>>,
    /// `faster_heuristics`.
    pub faster_heuristics: bool,
}

#[derive(Deserialize)]
struct TokenizerFile {
    prefix_search: Option<String>,
    suffix_search: Option<String>,
    infix_finditer: Option<String>,
    token_match: Option<String>,
    url_match: Option<String>,
    exceptions: BTreeMap<String, Vec<BTreeMap<u64, String>>>,
    faster_heuristics: bool,
}

/// The bytes of one component directory, for the component's own reader.
#[derive(Debug, Clone)]
pub struct ComponentFiles {
    /// Component name.
    pub name: String,
    /// `<name>/cfg`, when present.
    pub cfg: Option<serde_json::Value>,
    /// Every file under `<name>/`, by path relative to the component directory.
    pub files: BTreeMap<String, Vec<u8>>,
}

/// What [`Package::verify_all`] read for one file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FileCheck {
    /// Path relative to the package root.
    pub path: String,
    /// How it was decoded: `json`, `config`, `msgpack`, `npy` or `text`.
    pub kind: &'static str,
    /// Size in bytes.
    pub len: usize,
}

#[derive(Debug)]
enum Files {
    Dir(PathBuf),
    Memory(BTreeMap<String, Vec<u8>>),
}

impl Files {
    fn read(&self, rel: &str) -> Result<Vec<u8>, Error> {
        match self {
            Self::Dir(root) => {
                let path = root.join(rel);
                std::fs::read(&path).map_err(|source| Error::Io {
                    path: path.display().to_string(),
                    source,
                })
            }
            Self::Memory(files) => files.get(rel).cloned().ok_or_else(|| Error::Package {
                path: rel.to_owned(),
                detail: "not in the wheel".to_owned(),
            }),
        }
    }

    fn list(&self) -> Result<Vec<String>, Error> {
        match self {
            Self::Dir(root) => {
                let mut out = Vec::new();
                walk(root, root, &mut out)?;
                out.sort();
                Ok(out)
            }
            Self::Memory(files) => Ok(files.keys().cloned().collect()),
        }
    }
}

fn walk(root: &Path, dir: &Path, out: &mut Vec<String>) -> Result<(), Error> {
    let io = |source| Error::Io {
        path: dir.display().to_string(),
        source,
    };
    for entry in std::fs::read_dir(dir).map_err(io)? {
        let path = entry.map_err(io)?.path();
        if path.is_dir() {
            walk(root, &path, out)?;
        } else if let Ok(rel) = path.strip_prefix(root) {
            out.push(rel.to_string_lossy().replace('\\', "/"));
        }
    }
    Ok(())
}

fn json<T: for<'de> Deserialize<'de>>(path: &str, bytes: &[u8]) -> Result<T, Error> {
    serde_json::from_slice(bytes).map_err(|source| Error::Json {
        path: path.to_owned(),
        source,
    })
}

fn msgpack<T: for<'de> Deserialize<'de>>(path: &str, bytes: &[u8]) -> Result<T, Error> {
    rmp_serde::from_slice(bytes).map_err(|source| Error::Msgpack {
        path: path.to_owned(),
        source,
    })
}

/// A loaded package: metadata, config, tokenizer data and the vocabulary's NORM table.
#[derive(Debug)]
pub struct Package {
    files: Files,
    meta: Meta,
    config: Config,
    tokenizer: TokenizerData,
    lexeme_norm: HashMap<u64, String>,
}

impl Package {
    /// Open a package directory or a `.whl` file.
    ///
    /// # Errors
    ///
    /// [`Error::UnsupportedModel`] for any model but en_core_web_sm 3.8.0, and the read or
    /// decode error of `meta.json`, `config.cfg`, `tokenizer` or `vocab/lookups.bin`.
    pub fn open(path: &Path) -> Result<Self, Error> {
        if path.is_file() {
            Self::from_files(Files::Memory(read_wheel(path)?))
        } else {
            Self::from_files(Files::Dir(path.to_owned()))
        }
    }

    fn from_files(files: Files) -> Result<Self, Error> {
        let meta: Meta = json("meta.json", &files.read("meta.json")?)?;
        if (
            meta.lang.as_str(),
            meta.name.as_str(),
            meta.version.as_str(),
        ) != MODEL
        {
            return Err(Error::UnsupportedModel {
                found: format!("{}_{}-{}", meta.lang, meta.name, meta.version),
            });
        }
        let cfg_bytes = files.read("config.cfg")?;
        let config = Config::parse(&String::from_utf8_lossy(&cfg_bytes))?;
        let tokenizer = tokenizer_data(&files.read("tokenizer")?)?;
        let tables: HashMap<String, HashMap<u64, String>> =
            msgpack("vocab/lookups.bin", &files.read("vocab/lookups.bin")?)?;
        let lexeme_norm = tables.get("lexeme_norm").cloned().unwrap_or_default();
        Ok(Self {
            files,
            meta,
            config,
            tokenizer,
            lexeme_norm,
        })
    }

    /// `meta.json`.
    pub fn meta(&self) -> &Meta {
        &self.meta
    }

    /// `config.cfg`.
    pub fn config(&self) -> &Config {
        &self.config
    }

    /// The `tokenizer` file.
    pub fn tokenizer_data(&self) -> &TokenizerData {
        &self.tokenizer
    }

    /// The vocabulary's lexeme getters, with the package's `lexeme_norm` table.
    pub fn vocab(&self) -> Vocab {
        Vocab::new(self.lexeme_norm.clone())
    }

    /// `vocab/strings.json` as a [`StringStore`].
    ///
    /// # Errors
    ///
    /// The read or JSON error of `vocab/strings.json`.
    pub fn strings(&self) -> Result<StringStore, Error> {
        StringStore::from_json(
            "vocab/strings.json",
            &self.files.read("vocab/strings.json")?,
        )
    }

    /// The raw bytes of a file, by path relative to the package root.
    ///
    /// # Errors
    ///
    /// [`Error::Io`] or [`Error::Package`] when the file is missing.
    pub fn read(&self, rel: &str) -> Result<Vec<u8>, Error> {
        self.files.read(rel)
    }

    /// Every file under `<name>/`, with `cfg` parsed.
    ///
    /// # Errors
    ///
    /// [`Error::Package`] when the component is not in `meta.json`'s `components`, and read or
    /// JSON errors.
    pub fn component(&self, name: &str) -> Result<ComponentFiles, Error> {
        if !self.meta.components.iter().any(|c| c == name) {
            return Err(Error::Package {
                path: name.to_owned(),
                detail: "not a component of this package".to_owned(),
            });
        }
        let prefix = format!("{name}/");
        let mut files = BTreeMap::new();
        for rel in self.files.list()? {
            if let Some(inner) = rel.strip_prefix(&prefix) {
                files.insert(inner.to_owned(), self.files.read(&rel)?);
            }
        }
        let cfg = match files.get("cfg") {
            Some(bytes) => Some(json(&format!("{prefix}cfg"), bytes)?),
            None => None,
        };
        Ok(ComponentFiles {
            name: name.to_owned(),
            cfg,
            files,
        })
    }

    /// Read and decode every file of the package by its format.
    ///
    /// # Errors
    ///
    /// The first file that cannot be read or decoded.
    pub fn verify_all(&self) -> Result<Vec<FileCheck>, Error> {
        let mut out = Vec::new();
        for path in self.files.list()? {
            let bytes = self.files.read(&path)?;
            let base = path.rsplit('/').next().unwrap_or(&path);
            let kind = if path == "config.cfg" {
                Config::parse(&String::from_utf8_lossy(&bytes))?;
                "config"
            } else if base.ends_with(".json") || base == "cfg" || base == "vectors.cfg" {
                json::<IgnoredAny>(&path, &bytes)?;
                "json"
            } else if path == "vocab/vectors" {
                check_empty_npy(&path, &bytes)?;
                "npy"
            } else if matches!(base, "LICENSE" | "LICENSES_SOURCES" | "README.md") {
                std::str::from_utf8(&bytes).map_err(|e| Error::Package {
                    path: path.clone(),
                    detail: e.to_string(),
                })?;
                "text"
            } else {
                msgpack::<IgnoredAny>(&path, &bytes)?;
                "msgpack"
            };
            out.push(FileCheck {
                path,
                kind,
                len: bytes.len(),
            });
        }
        Ok(out)
    }
}

fn tokenizer_data(bytes: &[u8]) -> Result<TokenizerData, Error> {
    let raw: TokenizerFile = msgpack("tokenizer", bytes)?;
    let mut exceptions = BTreeMap::new();
    for (chunk, tokens) in raw.exceptions {
        let mut out = Vec::with_capacity(tokens.len());
        for mut attrs in tokens {
            let orth = attrs.remove(&ORTH);
            let norm = attrs.remove(&NORM);
            let (Some(orth), true) = (orth, attrs.is_empty()) else {
                return Err(Error::Package {
                    path: "tokenizer".to_owned(),
                    detail: format!("exception {chunk:?} sets attributes other than ORTH and NORM"),
                });
            };
            out.push(SpecialToken { orth, norm });
        }
        let joined: String = out.iter().map(|t| t.orth.as_str()).collect();
        if joined != chunk {
            return Err(Error::Package {
                path: "tokenizer".to_owned(),
                detail: format!("exception {chunk:?} does not concatenate to its key"),
            });
        }
        exceptions.insert(chunk, out);
    }
    Ok(TokenizerData {
        prefix_search: raw.prefix_search,
        suffix_search: raw.suffix_search,
        infix_finditer: raw.infix_finditer,
        token_match: raw.token_match,
        url_match: raw.url_match,
        exceptions,
        faster_heuristics: raw.faster_heuristics,
    })
}

/// `vocab/vectors`: NumPy's `.npy` format, version 1 header. en_core_web_sm has no static
/// vectors, so only the empty `(0, 0)` table is accepted; a non-empty one is out of scope.
fn check_empty_npy(path: &str, bytes: &[u8]) -> Result<(), Error> {
    let bad = |detail: &str| Error::Package {
        path: path.to_owned(),
        detail: detail.to_owned(),
    };
    let rest = bytes
        .strip_prefix(b"\x93NUMPY")
        .ok_or_else(|| bad("not a .npy file"))?;
    let header_len = match rest.get(..4) {
        Some(&[1, _, lo, hi]) => usize::from(u16::from_le_bytes([lo, hi])),
        _ => return Err(bad("unsupported .npy version")),
    };
    let header = rest
        .get(4..4 + header_len)
        .ok_or_else(|| bad("truncated header"))?;
    if !String::from_utf8_lossy(header).contains("'shape': (0, 0)") {
        return Err(bad("static vectors are not supported"));
    }
    Ok(())
}

fn read_wheel(path: &Path) -> Result<BTreeMap<String, Vec<u8>>, Error> {
    use std::io::Read as _;
    let zip_err = |source| Error::Zip {
        path: path.display().to_string(),
        source,
    };
    let file = std::fs::File::open(path).map_err(|source| Error::Io {
        path: path.display().to_string(),
        source,
    })?;
    let mut archive = zip::ZipArchive::new(file).map_err(zip_err)?;
    let names: Vec<String> = archive
        .file_names()
        .map(|name| name.map(std::borrow::Cow::into_owned))
        .collect::<Result<_, _>>()
        .map_err(zip_err)?;
    let roots: Vec<&str> = names
        .iter()
        .filter_map(|n| n.strip_suffix("config.cfg"))
        .collect();
    let [root] = roots.as_slice() else {
        return Err(Error::Package {
            path: path.display().to_string(),
            detail: format!(
                "expected one config.cfg in the wheel, found {}",
                roots.len()
            ),
        });
    };
    let root = (*root).to_owned();
    let mut files = BTreeMap::new();
    for name in &names {
        let Some(rel) = name.strip_prefix(&root) else {
            continue;
        };
        if rel.is_empty() || rel.ends_with('/') {
            continue;
        }
        let mut entry = archive.by_name(name).map_err(zip_err)?;
        let mut bytes = Vec::new();
        entry.read_to_end(&mut bytes).map_err(|source| Error::Io {
            path: name.clone(),
            source,
        })?;
        files.insert(rel.to_owned(), bytes);
    }
    Ok(files)
}
