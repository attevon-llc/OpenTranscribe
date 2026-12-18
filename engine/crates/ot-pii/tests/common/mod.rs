//! Shared helpers of the parity tests: the oracle's chunk format, the comparison, the data
//! paths and the fake GLiNER model.

pub(crate) mod fake_gliner;

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use ot_pii::{Analyzer, GlinerRecognizer, NerEntity, NlpArtifacts, RecognizerResult, Token};
use serde::Deserialize;
use sha2::{Digest, Sha256};

pub(crate) type TestResult = Result<(), Box<dyn std::error::Error>>;

/// `[entity, start, end, score, recognizer, score bits]`.
pub(crate) type Row = (String, usize, usize, f64, String, String);

/// One chunk of `scripts/bench/pii_oracle/dump_patterns.py`.
#[derive(Deserialize)]
pub(crate) struct Chunk {
    pub id: String,
    pub text: String,
    /// `[idx, len, lemma, vocab[lemma].is_stop or vocab[lemma].is_punct]`.
    pub tokens: Vec<(usize, usize, String, bool)>,
    pub keywords: Vec<String>,
    /// `[label, start_char, end_char]` of `doc.ents`.
    pub ents: Vec<(String, usize, usize)>,
    /// Every label the fake GLiNER was asked for (the `gliner` set only).
    #[serde(default)]
    pub labels: Vec<String>,
    pub results: Vec<Row>,
}

/// Presidio's `NlpArtifacts` of a chunk, from what the oracle recorded of spaCy's output.
pub(crate) fn recorded_nlp(chunk: &Chunk) -> NlpArtifacts {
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
    let ents = chunk
        .ents
        .iter()
        .map(|(label, start, end)| NerEntity {
            label: label.clone(),
            start: *start,
            end: *end,
        })
        .collect();
    NlpArtifacts::new(tokens, |lemma| {
        filtered.get(lemma).copied().unwrap_or(false)
    })
    .with_entities(ents)
}

/// The rows of a result list, with the score's IEEE bits as the oracle writes them.
pub(crate) fn rows(results: Vec<RecognizerResult>) -> Vec<Row> {
    results
        .into_iter()
        .map(|r| {
            let bits = format!("{:016x}", r.score.to_bits());
            (r.entity_type, r.start, r.end, r.score, r.recognizer, bits)
        })
        .collect()
}

#[derive(Default)]
pub(crate) struct Tally {
    pub chunks: usize,
    pub spans: usize,
    pub exact: usize,
    pub chars: usize,
    pub elapsed: Duration,
    pub failures: Vec<String>,
}

impl Tally {
    /// Compare one chunk's rows with the oracle's: entity, offsets, recognizer, score bits and
    /// order.
    pub(crate) fn compare(&mut self, chunk: &Chunk, got: Vec<Row>) {
        let key = |r: &Row| (r.0.clone(), r.1, r.2, r.4.clone(), r.5.clone());
        let want: Vec<_> = chunk.results.iter().map(key).collect();
        let have: Vec<_> = got.iter().map(key).collect();
        self.exact += want
            .iter()
            .enumerate()
            .filter(|(i, w)| have.get(*i) == Some(w))
            .count();
        if have != want {
            self.failures.push(format!(
                "{}:\n  want {:?}\n  got  {:?}",
                chunk.id, chunk.results, got
            ));
        }
    }

    pub(crate) fn assert_parity(&self, name: &str) {
        println!(
            "{name}: {} chunks, {} chars, {} spans, {} exact ({:.4}%), {:.3} s ({:.0} chars/s)",
            self.chunks,
            self.chars,
            self.spans,
            self.exact,
            if self.spans == 0 {
                100.0
            } else {
                100.0 * self.exact as f64 / self.spans as f64
            },
            self.elapsed.as_secs_f64(),
            self.chars as f64 / self.elapsed.as_secs_f64().max(1e-9),
        );
        assert!(
            self.failures.is_empty(),
            "{name}: {} chunks differ:\n{}",
            self.failures.len(),
            self.failures
                .iter()
                .take(10)
                .cloned()
                .collect::<Vec<_>>()
                .join("\n")
        );
        assert!(self.chunks > 0, "{name}: no chunks");
    }
}

/// The analyzer over the recorded spaCy output of every chunk.
pub(crate) fn check_recorded(
    analyzer: &Analyzer,
    chunks: &[Chunk],
    gliner: Option<&GlinerRecognizer>,
) -> Tally {
    let mut t = Tally::default();
    for chunk in chunks {
        t.chunks += 1;
        t.spans += chunk.results.len();
        let nlp = recorded_nlp(chunk);
        if nlp.keywords() != chunk.keywords.as_slice() {
            t.failures.push(format!("{}: keywords differ", chunk.id));
            continue;
        }
        t.chars += chunk.text.chars().count();
        let started = Instant::now();
        let outcome = analyzer.analyze_with(&chunk.text, &nlp, gliner);
        t.elapsed += started.elapsed();
        match outcome {
            Ok(got) => t.compare(chunk, rows(got)),
            Err(e) => t.failures.push(format!("{}: {e}", chunk.id)),
        }
    }
    t
}

pub(crate) fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

pub(crate) fn load(path: &Path) -> Result<Vec<Chunk>, Box<dyn std::error::Error>> {
    Ok(serde_json::from_slice(&std::fs::read(path)?)?)
}

/// The third-party sets' directory: `$OT_PII_PARITY_DIR`, else the main checkout's git-ignored
/// `.claude/work/model-parity/pii-patterns/`, whichever worktree runs this.
pub(crate) fn third_party_dir() -> Result<PathBuf, Box<dyn std::error::Error>> {
    if let Some(dir) = std::env::var_os("OT_PII_PARITY_DIR") {
        return Ok(PathBuf::from(dir));
    }
    let out = std::process::Command::new("git")
        .args(["rev-parse", "--path-format=absolute", "--git-common-dir"])
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .output()?;
    let common = PathBuf::from(String::from_utf8(out.stdout)?.trim());
    Ok(common
        .parent()
        .ok_or("no main checkout")?
        .join(".claude/work/model-parity/pii-patterns"))
}

/// A parity set: its file name and chunks.
pub(crate) type NamedSet = (String, Vec<Chunk>);

/// Every set the committed manifest names, each verified by sha256 before it is read.
pub(crate) fn third_party_sets() -> Result<Vec<NamedSet>, Box<dyn std::error::Error>> {
    let dir = third_party_dir()?;
    let manifest = std::fs::read_to_string(fixtures().join("third_party.sha256"))?;
    let mut sets = Vec::new();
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
        sets.push((name.to_owned(), serde_json::from_slice(&bytes)?));
    }
    assert!(!sets.is_empty(), "the manifest names no set");
    Ok(sets)
}
