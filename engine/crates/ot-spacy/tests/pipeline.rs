//! Parity of the whole `en_core_web_sm` pipeline with Python spaCy (RF-S3, plan §4.3).
//!
//! Goldens come from `scripts/spacy_oracle/dump_pipeline.py` (CPU, the backend venv's spaCy
//! 3.8.18). `pipeline_inhouse.golden.jsonl` holds only in-house strings and is committed. Each
//! document carries what the attribute ruler received from the model components, so the rule
//! half (attribute ruler + lemmatizer) is tested on every run without the model weights, against
//! the committed copy of `attribute_ruler/patterns` and `lemmatizer/lookups/lookups.bin`. The
//! end-to-end tests need the installed package (`OT_SPACY_PACKAGE`), and the Earnings-21 /
//! baseline-3 / TOK-ADV gate also its dumps outside git (`OT_SPACY_PARITY_DIR`), verified
//! against a committed sha256 manifest: they are `#[ignore]`d and fail loudly when the data is
//! missing or changed.

#[expect(
    dead_code,
    reason = "the helpers are shared with tests/parity.rs; this binary uses the data-file subset"
)]
mod common;

use std::path::Path;
use std::time::Instant;

use common::{TestResult, data_dir, fixtures, full_package_dir, read_jsonl, verify_manifest};
use ot_spacy::attribute_ruler::AttributeRuler;
use ot_spacy::language::{ModelOutput, apply_rules};
use ot_spacy::lemmatizer::Lemmatizer;
use ot_spacy::oracle::{PIPELINE_COLUMNS, pipeline_row, pipeline_token_row};
use ot_spacy::{Language, Package, Tokenizer};
use serde_json::Value;

const GOLDEN: &str = "pipeline_inhouse.golden.jsonl";

/// The header and the documents of a `dump_pipeline.py` file.
fn golden(path: &Path) -> Result<Vec<Value>, Box<dyn std::error::Error>> {
    let mut rows = read_jsonl(path)?;
    if rows.is_empty() {
        return Err(format!("{} is empty", path.display()).into());
    }
    let header = rows.remove(0);
    if header["columns"] != serde_json::json!(PIPELINE_COLUMNS) {
        return Err(format!("{}: columns are not PIPELINE_COLUMNS", path.display()).into());
    }
    Ok(rows)
}

fn model_output(doc: &Value) -> Result<ModelOutput, serde_json::Error> {
    let nn = &doc["nn"];
    Ok(ModelOutput {
        tags: serde_json::from_value(nn["tags"].clone())?,
        heads: serde_json::from_value(nn["heads"].clone())?,
        deps: serde_json::from_value(nn["deps"].clone())?,
    })
}

/// Differences of one column over the documents: count and the first examples.
#[derive(Default)]
struct Report {
    docs: usize,
    tokens: usize,
    bad_docs: Vec<String>,
}

impl Report {
    fn check(&mut self, id: &str, got: &Value, want: &Value) {
        self.docs += 1;
        self.tokens += want["tokens"].as_array().map_or(0, Vec::len);
        if got == want {
            return;
        }
        let mut what = Vec::new();
        for key in ["text", "nn", "ents"] {
            if got[key] != want[key] {
                what.push(format!("{key}: rust {} python {}", got[key], want[key]));
            }
        }
        let (g, w) = (&got["tokens"], &want["tokens"]);
        let empty = Vec::new();
        let (g, w) = (
            g.as_array().unwrap_or(&empty),
            w.as_array().unwrap_or(&empty),
        );
        if g.len() != w.len() {
            what.push(format!("{} tokens, python {}", g.len(), w.len()));
        }
        if let Some(i) = g.iter().zip(w).position(|(a, b)| a != b) {
            what.push(format!("token {i}: rust {} python {}", g[i], w[i]));
        }
        self.bad_docs.push(format!("{id}: {}", what.join("; ")));
    }

    fn assert_clean(&self, what: &str) {
        assert!(
            self.bad_docs.is_empty(),
            "{what}: {} of {} documents differ:\n{}",
            self.bad_docs.len(),
            self.docs,
            self.bad_docs
                .iter()
                .take(20)
                .cloned()
                .collect::<Vec<_>>()
                .join("\n")
        );
    }
}

/// The rule half on the committed goldens: given spaCy's tags and parse, the attribute ruler
/// and the lemmatizer produce spaCy's final tags, POS, morphology, lemmas and labels.
#[test]
fn rules_match_spacy_on_the_in_house_goldens() -> TestResult {
    let package = Package::open(&fixtures().join("en_core_web_sm-3.8.0-tokenizer"))?;
    let tokenizer = Tokenizer::from_package(&package)?;
    let ruler = AttributeRuler::from_bytes(&package.read("attribute_ruler/patterns")?)?;
    let lemmatizer = Lemmatizer::from_bytes(&package.read("lemmatizer/lookups/lookups.bin")?)?;
    let docs = golden(&fixtures().join(GOLDEN))?;
    assert_eq!(docs.len(), 45);
    let mut report = Report::default();
    for want in &docs {
        let id = want["id"].as_str().ok_or("id")?;
        let doc = tokenizer.tokenize(want["text"].as_str().ok_or("text")?)?;
        let sent_starts = want["tokens"]
            .as_array()
            .ok_or("tokens")?
            .iter()
            .map(|t| {
                t[10]
                    .as_i64()
                    .and_then(|v| i8::try_from(v).ok())
                    .ok_or("sent_start")
            })
            .collect::<Result<Vec<i8>, _>>()?;
        let annotations =
            apply_rules(&ruler, &lemmatizer, &doc, &model_output(want)?, sent_starts)?;
        let tokens: Vec<Value> = doc
            .tokens
            .iter()
            .zip(&annotations)
            .map(|(t, a)| pipeline_token_row(t, a))
            .collect();
        let mut got = want.clone();
        got["tokens"] = Value::Array(tokens);
        report.check(id, &got, want);
    }
    report.assert_clean("in-house rule half");
    assert!(report.tokens > 700, "{} tokens", report.tokens);
    Ok(())
}

fn language() -> Result<Language, Box<dyn std::error::Error>> {
    Ok(Language::load(&full_package_dir())?)
}

/// Run `language.pipe` over a dump's texts and compare every document; prints throughput.
fn compare_dump(
    language: &Language,
    path: &Path,
    threads: usize,
) -> Result<Report, Box<dyn std::error::Error>> {
    let docs = golden(path)?;
    let texts: Vec<&str> = docs
        .iter()
        .map(|d| d["text"].as_str().ok_or("text"))
        .collect::<Result<_, _>>()?;
    let started = Instant::now();
    let results = language.pipe(&texts, threads);
    let seconds = started.elapsed().as_secs_f64();
    let mut report = Report::default();
    for (want, got) in docs.iter().zip(results) {
        let id = want["id"].as_str().ok_or("id")?;
        report.check(id, &pipeline_row(id, &got?), want);
    }
    println!(
        "{}: {} documents, {} tokens, {threads} threads, {seconds:.2} s, {:.1} us/token, {:.1} docs/s",
        path.file_name()
            .map_or_else(String::new, |n| n.to_string_lossy().into_owned()),
        report.docs,
        report.tokens,
        seconds * 1e6 / report.tokens.max(1) as f64,
        report.docs as f64 / seconds
    );
    Ok(report)
}

/// The whole pipeline from text on the committed goldens, one thread and four: identical
/// tokens, model output, tags, POS, morphology, lemmas, parse, sentence starts and entities.
#[test]
#[ignore = "needs the installed en_core_web_sm 3.8.0 (OT_SPACY_PACKAGE, default: the backend venv)"]
fn the_pipeline_matches_spacy_on_the_in_house_goldens() -> TestResult {
    let language = language()?;
    for threads in [1, 4] {
        compare_dump(&language, &fixtures().join(GOLDEN), threads)?.assert_clean("in-house");
    }
    Ok(())
}

/// Leg S-1 / P-n gate (plan §4.3): every Earnings-21 turn and transcript, every baseline-3
/// document and the 10,000 TOK-ADV strings identical to Python spaCy.
#[test]
#[ignore = "needs OT_SPACY_PACKAGE and the pipeline dumps outside git (OT_SPACY_PARITY_DIR)"]
fn the_pipeline_matches_spacy_on_earnings21_baseline3_and_tok_adv() -> TestResult {
    let dir = data_dir(
        "OT_SPACY_PARITY_DIR",
        concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../.claude/work/model-parity/spacy"
        ),
    );
    let manifest = fixtures().join("pipeline_parity.sha256");
    assert_eq!(verify_manifest(&dir, &manifest)?, 3);
    let language = language()?;
    for name in [
        "e21.pipeline.jsonl",
        "b3.pipeline.jsonl",
        "tok_adv.pipeline.jsonl",
    ] {
        compare_dump(&language, &dir.join(name), 4)?.assert_clean(name);
    }
    Ok(())
}
