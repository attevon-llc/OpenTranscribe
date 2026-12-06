//! Parity with v0.7.0's Presidio analyzer, chunk by chunk (`scripts/pii_oracle/dump_patterns.py`).
//!
//! Every chunk must give the oracle's rows exactly: the same `(entity, start, end, recognizer)`
//! in the same order, and the same score to the bit (the plan's bar is |Δ| ≤ 1e-9; the
//! arithmetic is the same IEEE operations, so anything but equality is a defect). The keyword
//! list Presidio derives from the lemmas is checked on the way.
//!
//! The in-house sets (PII-300 and PII-ADV) are committed; the third-party sets (baseline-3
//! turns, the v0.7.0 baseline-3 transcripts, Earnings-21, Nemotron-PII) stay outside git and
//! are checked against `tests/fixtures/third_party.sha256` before use:
//! `cargo test -p ot-pii --test golden_patterns -- --ignored`.

use std::collections::HashMap;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use ot_pii::{Analyzer, NlpArtifacts, Token};
use serde::Deserialize;
use sha2::{Digest, Sha256};

#[derive(Deserialize)]
struct Chunk {
    id: String,
    text: String,
    tokens: Vec<(usize, usize, String, bool)>,
    keywords: Vec<String>,
    results: Vec<(String, usize, usize, f64, String, String)>,
}

#[derive(Default)]
struct Tally {
    chunks: usize,
    spans: usize,
    exact: usize,
    chars: usize,
    analyze: Duration,
    failures: Vec<String>,
}

fn nlp_of(chunk: &Chunk) -> NlpArtifacts {
    let filtered: HashMap<&str, bool> = chunk
        .tokens
        .iter()
        .map(|(_, _, lemma, f)| (lemma.as_str(), *f))
        .collect();
    let tokens = chunk
        .tokens
        .iter()
        .map(|(idx, len, lemma, _)| Token {
            idx: *idx,
            len: *len,
            lemma: lemma.clone(),
        })
        .collect();
    NlpArtifacts::new(tokens, |lemma| {
        filtered.get(lemma).copied().unwrap_or(false)
    })
}

fn check(analyzer: &Analyzer, chunks: &[Chunk]) -> Tally {
    let mut t = Tally::default();
    for chunk in chunks {
        t.chunks += 1;
        t.spans += chunk.results.len();
        let nlp = nlp_of(chunk);
        if nlp.keywords() != chunk.keywords.as_slice() {
            t.failures.push(format!("{}: keywords differ", chunk.id));
            continue;
        }
        t.chars += chunk.text.chars().count();
        let started = Instant::now();
        let outcome = analyzer.analyze(&chunk.text, &nlp);
        t.analyze += started.elapsed();
        let got = match outcome {
            Ok(got) => got,
            Err(e) => {
                t.failures.push(format!("{}: {e}", chunk.id));
                continue;
            }
        };
        let got: Vec<(String, usize, usize, f64, String, String)> = got
            .into_iter()
            .map(|r| {
                let bits = format!("{:016x}", r.score.to_bits());
                (r.entity_type, r.start, r.end, r.score, r.recognizer, bits)
            })
            .collect();
        let key = |r: &(String, usize, usize, f64, String, String)| {
            (r.0.clone(), r.1, r.2, r.4.clone(), r.5.clone())
        };
        let want: Vec<_> = chunk.results.iter().map(key).collect();
        let have: Vec<_> = got.iter().map(key).collect();
        t.exact += want
            .iter()
            .enumerate()
            .filter(|(i, w)| have.get(*i) == Some(w))
            .count();
        if have != want {
            t.failures.push(format!(
                "{}:\n  want {:?}\n  got  {:?}",
                chunk.id, chunk.results, got
            ));
        }
    }
    t
}

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

fn load(path: &PathBuf) -> Result<Vec<Chunk>, Box<dyn std::error::Error>> {
    Ok(serde_json::from_slice(&std::fs::read(path)?)?)
}

fn assert_parity(name: &str, t: &Tally) {
    println!(
        "{name}: {} chunks, {} chars, {} spans, {} exact ({:.4}%), analyze {:.3} s",
        t.chunks,
        t.chars,
        t.spans,
        t.exact,
        if t.spans == 0 {
            100.0
        } else {
            100.0 * t.exact as f64 / t.spans as f64
        },
        t.analyze.as_secs_f64()
    );
    assert!(
        t.failures.is_empty(),
        "{name}: {} chunks differ:\n{}",
        t.failures.len(),
        t.failures
            .iter()
            .take(10)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
    assert!(t.chunks > 0, "{name}: no chunks");
}

#[test]
fn pii300_matches_presidio() -> Result<(), Box<dyn std::error::Error>> {
    let analyzer = Analyzer::new()?;
    let chunks = load(&fixtures().join("golden_pii300.json"))?;
    assert_eq!(chunks.len(), 300);
    assert_parity("pii300", &check(&analyzer, &chunks));
    Ok(())
}

#[test]
fn adversarial_set_matches_presidio() -> Result<(), Box<dyn std::error::Error>> {
    let analyzer = Analyzer::new()?;
    let chunks = load(&fixtures().join("golden_adv.json"))?;
    assert_parity("adv", &check(&analyzer, &chunks));
    Ok(())
}

/// The third-party sets, outside git (`<main checkout>/.claude/work/model-parity/pii-patterns/`
/// or `$OT_PII_PARITY_DIR`), each verified by sha256 first.
#[test]
#[ignore = "needs the third-party parity sets outside git; run with --ignored"]
fn third_party_sets_match_presidio() -> Result<(), Box<dyn std::error::Error>> {
    let dir = match std::env::var_os("OT_PII_PARITY_DIR") {
        Some(dir) => PathBuf::from(dir),
        None => {
            // The main checkout holds the git-ignored work tree, whichever worktree runs this.
            let out = std::process::Command::new("git")
                .args(["rev-parse", "--path-format=absolute", "--git-common-dir"])
                .current_dir(env!("CARGO_MANIFEST_DIR"))
                .output()?;
            let common = PathBuf::from(String::from_utf8(out.stdout)?.trim());
            common
                .parent()
                .ok_or("no main checkout")?
                .join(".claude/work/model-parity/pii-patterns")
        }
    };
    let manifest = std::fs::read_to_string(fixtures().join("third_party.sha256"))?;
    let analyzer = Analyzer::new()?;
    let mut sets = 0;
    for line in manifest.lines() {
        let Some((digest, name)) = line.split_once("  ") else {
            continue;
        };
        let path = dir.join(name);
        let bytes = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let got: String = Sha256::digest(&bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        assert_eq!(got, digest, "{name} is not the recorded file");
        let chunks: Vec<Chunk> = serde_json::from_slice(&bytes)?;
        assert_parity(name, &check(&analyzer, &chunks));
        sets += 1;
    }
    assert!(sets > 0, "the manifest names no set");
    Ok(())
}
