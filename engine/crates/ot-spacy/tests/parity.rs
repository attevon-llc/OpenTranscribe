//! Parity of the package reader, string ids, lexeme attributes and tokenizer with Python spaCy.
//!
//! Fixtures come from `scripts/spacy_oracle/` (CPU, the backend venv's spaCy 3.8.18):
//! `hash_vectors.jsonl` (`dump_tokens.py hash-vectors`), `package_facts.json` (`package-facts`),
//! `tok_adv.jsonl` (`tok-adv`, in-house strings only) and `tok_adv.golden.jsonl` (`dump --compact`).
//! Dataset-derived sets are never committed: their tests are opt-in (`#[ignore]`), read the data
//! from an absolute path (overridable by an environment variable) and verify it against a
//! committed sha256 manifest before comparing, so a missing or changed file fails loudly.

mod common;

use std::io::Write as _;
use std::path::PathBuf;

use common::{
    TestResult, compare_compact, compare_full, data_dir, fixtures, read_jsonl, tokenizer,
    tokenizer_package, verify_manifest,
};
use ot_spacy::strings::{hash_string, string_id};
use ot_spacy::{Error, Package};
use sha2::{Digest, Sha256};

fn facts() -> Result<serde_json::Value, Box<dyn std::error::Error>> {
    let text = std::fs::read_to_string(fixtures().join("package_facts.json"))?;
    Ok(serde_json::from_str(&text)?)
}

#[test]
fn string_hashes_and_ids_equal_pythons_for_1000_strings() -> TestResult {
    let rows = read_jsonl(&fixtures().join("hash_vectors.jsonl"))?;
    assert_eq!(rows.len(), 1000);
    for row in rows {
        let s = row["s"].as_str().ok_or("s")?;
        assert_eq!(Some(hash_string(s)), row["hash"].as_u64(), "hash of {s:?}");
        assert_eq!(Some(string_id(s)), row["id"].as_u64(), "id of {s:?}");
    }
    Ok(())
}

#[test]
fn the_tokenizer_files_load_with_pythons_counts() -> TestResult {
    let package = tokenizer_package()?;
    let facts = facts()?;
    let data = package.tokenizer_data();
    assert_eq!(
        Some(data.exceptions.len() as u64),
        facts["tokenizer_exceptions"].as_u64()
    );
    assert_eq!(
        Some(package.vocab().lexeme_norm().len() as u64),
        facts["lexeme_norm_entries"].as_u64()
    );
    assert!(data.faster_heuristics);
    assert_eq!(package.meta().pipeline.len(), 6);
    let cfg = package.config();
    assert_eq!(
        cfg.value("components.ner.model.tok2vec.embed", "rows")?,
        serde_json::json!([5000, 1000, 2500, 2500])
    );
    assert_eq!(
        cfg.value("components.tok2vec.model.embed", "width")?,
        serde_json::json!(96)
    );
    Ok(())
}

#[test]
fn another_model_is_refused() -> TestResult {
    let dir = tempfile::tempdir()?;
    let src = fixtures().join("en_core_web_sm-3.8.0-tokenizer");
    let meta = std::fs::read_to_string(src.join("meta.json"))?;
    std::fs::write(
        dir.path().join("meta.json"),
        meta.replacen("\"3.8.0\"", "\"3.7.1\"", 1),
    )?;
    match Package::open(dir.path()) {
        Err(Error::UnsupportedModel { found }) => assert_eq!(found, "en_core_web_sm-3.7.1"),
        other => return Err(format!("expected UnsupportedModel, got {other:?}").into()),
    }
    Ok(())
}

#[test]
fn a_wheel_reads_like_the_directory() -> TestResult {
    let src = fixtures().join("en_core_web_sm-3.8.0-tokenizer");
    let dir = tempfile::tempdir()?;
    let wheel = dir.path().join("en_core_web_sm-3.8.0-py3-none-any.whl");
    let mut zip = zip::ZipWriter::new(std::fs::File::create(&wheel)?);
    let opts = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);
    zip.start_file("en_core_web_sm/meta.json", opts)?;
    zip.write_all(b"{}")?;
    for rel in [
        "meta.json",
        "config.cfg",
        "tokenizer",
        "LICENSE",
        "vocab/lookups.bin",
    ] {
        zip.start_file(format!("en_core_web_sm/en_core_web_sm-3.8.0/{rel}"), opts)?;
        zip.write_all(&std::fs::read(src.join(rel))?)?;
    }
    zip.finish()?;
    let from_wheel = Package::open(&wheel)?;
    let from_dir = tokenizer_package()?;
    assert_eq!(from_wheel.read("tokenizer")?, from_dir.read("tokenizer")?);
    assert_eq!(
        from_wheel.tokenizer_data().exceptions,
        from_dir.tokenizer_data().exceptions
    );
    assert_eq!(from_wheel.verify_all()?.len(), 5);
    Ok(())
}

#[test]
fn exception_norms_override_the_lexeme_norm() -> TestResult {
    let doc = tokenizer()?.tokenize("(don't) 10am 'Cause gonna")?;
    let got: Vec<(&str, &str)> = doc
        .tokens
        .iter()
        .map(|t| (t.text(), t.norm_text()))
        .collect();
    assert_eq!(
        got,
        [
            ("(", "("),
            ("do", "do"),
            ("n't", "not"),
            (")", ")"),
            ("10", "10"),
            ("am", "a.m."),
            ("'Cause", "because"),
            ("gon", "going"),
            ("na", "to"),
        ]
    );
    Ok(())
}

/// TOK-ADV: 10,000 in-house adversarial strings; boundaries exact and every attribute's ids
/// equal.
#[test]
fn tok_adv_matches_python_spacy() -> TestResult {
    let report = compare_compact(
        &tokenizer()?,
        &fixtures().join("tok_adv.jsonl"),
        &fixtures().join("tok_adv.golden.jsonl"),
    )?;
    assert_eq!(report.strings, 10_000);
    assert!(
        report.failures.is_empty(),
        "TOK-ADV mismatches by kind {:?} of {} strings; first:\n{}",
        report.failures,
        report.strings,
        report.examples.join("\n")
    );
    Ok(())
}

/// TOK-E21W: 2,500 windows of Earnings-21 text (CC BY-SA 4.0, so never committed), read from
/// the git-ignored benchmark tree and checked against the committed sha256 manifest first.
#[test]
#[ignore = "opt-in: Earnings-21 windows outside git (OT_SPACY_TOK_E21_DIR, default benchmark/model_parity/spacy)"]
fn tok_e21_windows_match_python_spacy() -> TestResult {
    let dir = data_dir(
        "OT_SPACY_TOK_E21_DIR",
        "/mnt/nvm/repos/transcribe-app/benchmark/model_parity/spacy",
    );
    assert_eq!(
        verify_manifest(&dir, &fixtures().join("tok_e21.sha256"))?,
        2
    );
    let report = compare_compact(
        &tokenizer()?,
        &dir.join("tok_e21.jsonl"),
        &dir.join("tok_e21.golden.jsonl"),
    )?;
    println!(
        "tok_e21: {} strings, mismatches {:?}",
        report.strings, report.failures
    );
    assert!(
        report.failures.is_empty(),
        "TOK-E21W mismatches {:?}; first:\n{}",
        report.failures,
        report.examples.join("\n")
    );
    Ok(())
}

/// Leg S-1 (plan §5.3): every column of the Earnings-21 and baseline-3 oracle dumps, read
/// from outside git and checked against `tests/fixtures/s1_oracle.sha256` first.
#[test]
#[ignore = "opt-in: oracle dumps outside git (OT_SPACY_PARITY_DIR, default .claude/work/model-parity/spacy)"]
fn earnings21_and_baseline3_tokens_match_python() -> TestResult {
    let dir = data_dir(
        "OT_SPACY_PARITY_DIR",
        "/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/spacy",
    );
    assert_eq!(
        verify_manifest(&dir, &fixtures().join("s1_oracle.sha256"))?,
        4
    );
    let tokenizer = tokenizer()?;
    let mut all_bad = Vec::new();
    for set in ["e21", "b3"] {
        let started = std::time::Instant::now();
        let (docs, tokens, bad) =
            compare_full(&tokenizer, &dir.join(format!("{set}.tokens.jsonl")))?;
        println!(
            "{set}: {} / {docs} documents identical, {tokens} tokens, {:.1} s",
            docs - bad.len(),
            started.elapsed().as_secs_f64()
        );
        all_bad.extend(bad);
    }
    assert!(
        all_bad.is_empty(),
        "{} documents differ:\n{}",
        all_bad.len(),
        all_bad
            .iter()
            .take(20)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
    Ok(())
}

fn full_package_dir() -> PathBuf {
    std::env::var_os("OT_SPACY_PACKAGE").map_or_else(
        || {
            PathBuf::from(
                "/mnt/nvm/repos/transcribe-app/backend/venv/lib/python3.12/site-packages/\
                 en_core_web_sm/en_core_web_sm-3.8.0",
            )
        },
        PathBuf::from,
    )
}

/// The whole installed package: every file read and decoded, bytes equal to the oracle's
/// sha256, and `vocab/strings.json` loading to Python's `StringStore` length.
#[test]
#[ignore = "needs the installed en_core_web_sm 3.8.0 (OT_SPACY_PACKAGE, default: the backend venv)"]
fn the_full_package_reads_every_file() -> TestResult {
    let package = Package::open(&full_package_dir())?;
    let facts = facts()?;
    let mut want: Vec<String> = facts["files_sha256sum"]
        .as_array()
        .ok_or("files_sha256sum")?
        .iter()
        .filter_map(|line| line.as_str().map(str::to_owned))
        .collect();
    want.sort();
    let mut got = Vec::new();
    for check in package.verify_all()? {
        let sha: String = Sha256::digest(package.read(&check.path)?)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        got.push(format!("{sha}  {}", check.path));
    }
    got.sort();
    assert_eq!(got, want);
    assert_eq!(
        Some(package.strings()?.len() as u64),
        facts["string_store_len"].as_u64()
    );
    for name in &package.meta().components {
        let component = package.component(name)?;
        assert!(
            component.files.contains_key("model")
                || name == "attribute_ruler"
                || name == "lemmatizer"
        );
    }
    let ner = package.component("ner")?;
    assert!(ner.files.contains_key("moves") && ner.cfg.is_some());
    Ok(())
}
