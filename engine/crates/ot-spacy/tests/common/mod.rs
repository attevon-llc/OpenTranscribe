//! Shared helpers for the parity tests: fixture paths, JSONL reading, the oracle's digest.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use ot_spacy::oracle::{COLUMNS, token_row};
use ot_spacy::{Attr, Doc, Package, Tokenizer};
use serde_json::Value;
use sha2::{Digest, Sha256};

pub(crate) type TestResult = Result<(), Box<dyn std::error::Error>>;

pub(crate) fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

/// The committed copy of the package files the tokenizer reads (MIT, see its LICENSE).
pub(crate) fn tokenizer_package() -> Result<Package, ot_spacy::Error> {
    Package::open(&fixtures().join("en_core_web_sm-3.8.0-tokenizer"))
}

pub(crate) fn tokenizer() -> Result<Tokenizer, ot_spacy::Error> {
    Tokenizer::from_package(&tokenizer_package()?)
}

pub(crate) fn read_jsonl(path: &Path) -> Result<Vec<Value>, Box<dyn std::error::Error>> {
    let text = std::fs::read_to_string(path)?;
    let mut out = Vec::new();
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        out.push(serde_json::from_str(line)?);
    }
    Ok(out)
}

/// `sha256(doc.to_array(attr).astype("<u8").tobytes()).hexdigest()[:8]`, as dump_tokens.py.
pub(crate) fn digest(doc: &Doc, attr: Attr) -> String {
    let mut hasher = Sha256::new();
    for value in doc.to_array(attr) {
        hasher.update(value.to_le_bytes());
    }
    let full = hasher.finalize();
    full.iter().take(4).map(|b| format!("{b:02x}")).collect()
}

/// `[idx, len, spacy]` per token, as the compact goldens store them.
pub(crate) fn bounds(doc: &Doc) -> Vec<[u64; 3]> {
    doc.tokens
        .iter()
        .map(|t| {
            [
                t.idx as u64,
                t.text().chars().count() as u64,
                u64::from(t.spacy),
            ]
        })
        .collect()
}

/// The installed en_core_web_sm 3.8.0: `OT_SPACY_PACKAGE`, else the backend venv's copy.
pub(crate) fn full_package_dir() -> PathBuf {
    data_dir(
        "OT_SPACY_PACKAGE",
        concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../backend/venv/lib/python3.12/site-packages/",
            "en_core_web_sm/en_core_web_sm-3.8.0"
        ),
    )
}

/// A data directory outside git: `env` if set, else `default`.
pub(crate) fn data_dir(env: &str, default: &str) -> PathBuf {
    std::env::var_os(env).map_or_else(|| PathBuf::from(default), PathBuf::from)
}

/// Check every `<sha256>  <name>` line of a committed manifest against `dir/<name>`; `#` lines
/// are comments. A missing file or a different digest is an error, never a skip.
pub(crate) fn verify_manifest(
    dir: &Path,
    manifest: &Path,
) -> Result<usize, Box<dyn std::error::Error>> {
    let mut checked = 0;
    for line in std::fs::read_to_string(manifest)?.lines() {
        if line.trim().is_empty() || line.starts_with('#') {
            continue;
        }
        let (want, name) = line.split_once("  ").ok_or("bad manifest line")?;
        let path = dir.join(name);
        let bytes = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let got: String = Sha256::digest(&bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if got != want {
            return Err(format!(
                "{} has sha256 {got}, the manifest says {want}",
                path.display()
            )
            .into());
        }
        checked += 1;
    }
    Ok(checked)
}

/// Mismatches of a compact golden (`dump_tokens.py dump --compact`): counts by kind
/// (`BOUNDS` or an attribute name) and the first examples.
pub(crate) struct CompactReport {
    pub strings: usize,
    pub failures: BTreeMap<String, usize>,
    pub examples: Vec<String>,
}

pub(crate) fn compare_compact(
    tokenizer: &Tokenizer,
    inputs: &Path,
    golden: &Path,
) -> Result<CompactReport, Box<dyn std::error::Error>> {
    let inputs = read_jsonl(inputs)?;
    let golden = read_jsonl(golden)?;
    let (header, rows) = golden.split_first().ok_or("empty golden")?;
    let attrs: Vec<Attr> = header["digest_attrs"]
        .as_array()
        .ok_or("digest_attrs")?
        .iter()
        .filter_map(|a| a.as_str().and_then(Attr::from_name))
        .collect();
    if attrs != Attr::ALL || inputs.len() != rows.len() {
        return Err("golden does not match its inputs or the attribute list".into());
    }
    let mut report = CompactReport {
        strings: rows.len(),
        failures: BTreeMap::new(),
        examples: Vec::new(),
    };
    for (input, want) in inputs.iter().zip(rows) {
        let text = input["text"].as_str().ok_or("text")?;
        let doc = tokenizer.tokenize(text)?;
        let want_bounds: Vec<[u64; 3]> = serde_json::from_value(want["tokens"].clone())?;
        let mut bad = Vec::new();
        if bounds(&doc) != want_bounds {
            bad.push("BOUNDS".to_owned());
        } else {
            for attr in Attr::ALL {
                if want["d"][attr.name()].as_str() != Some(digest(&doc, attr).as_str()) {
                    bad.push(attr.name().to_owned());
                }
            }
        }
        for b in &bad {
            *report.failures.entry(b.clone()).or_default() += 1;
        }
        if !bad.is_empty() && report.examples.len() < 15 {
            let got: Vec<&str> = doc.tokens.iter().map(|t| t.text()).collect();
            report
                .examples
                .push(format!("{} {text:?} {bad:?} rust={got:?}", input["id"]));
        }
    }
    Ok(report)
}

/// A full oracle dump (`dump_tokens.py dump`): documents, tokens, and the documents that differ
/// in any column.
pub(crate) fn compare_full(
    tokenizer: &Tokenizer,
    path: &Path,
) -> Result<(usize, usize, Vec<String>), Box<dyn std::error::Error>> {
    let text = std::fs::read_to_string(path)?;
    let mut lines = text.lines().filter(|l| !l.trim().is_empty());
    let header: Value = serde_json::from_str(lines.next().ok_or("empty dump")?)?;
    if header["columns"] != serde_json::json!(COLUMNS) {
        return Err("the dump's columns are not oracle::COLUMNS".into());
    }
    let (mut docs, mut tokens, mut bad) = (0, 0, Vec::new());
    for line in lines {
        let doc_in: Value = serde_json::from_str(line)?;
        let doc = tokenizer.tokenize(doc_in["text"].as_str().ok_or("text")?)?;
        let want = doc_in["tokens"].as_array().ok_or("tokens")?;
        docs += 1;
        tokens += want.len();
        let got: Vec<Value> = doc.tokens.iter().map(token_row).collect();
        if got != *want {
            let first = got
                .iter()
                .zip(want)
                .position(|(g, w)| g != w)
                .unwrap_or(got.len().min(want.len()));
            bad.push(format!(
                "{}: token {first}: rust {:?} python {:?}",
                doc_in["id"],
                got.get(first),
                want.get(first)
            ));
        }
    }
    Ok((docs, tokens, bad))
}
