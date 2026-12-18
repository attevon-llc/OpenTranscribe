//! The whole v0.7.0 analyzer in Rust: `ot-spacy`'s `en_core_web_sm` produces the tokens, lemmas
//! and entities, the analyzer the rows, and both must equal what Python spaCy and Presidio
//! produced for every chunk of every set (`scripts/bench/pii_oracle/dump_patterns.py`). A difference
//! in spaCy's output is reported as such before the rows are compared.
//!
//! Needs the installed `en_core_web_sm-3.8.0` (`OT_SPACY_PACKAGE`, else the backend venv's copy),
//! so the tests are `#[ignore]`d; the third-party sets also need their files outside git:
//!
//! ```text
//! cargo test --release -p ot-pii --test end_to_end -- --ignored --nocapture
//! ```
//!
//! Each set prints its throughput: spaCy and the analyzer together, one thread.

#[expect(
    dead_code,
    reason = "the helpers are shared with tests/golden_patterns.rs, which also replays recorded spaCy output"
)]
mod common;

use std::path::PathBuf;
use std::sync::Arc;
use std::time::Instant;

use common::fake_gliner::FakeGliner;
use common::{Chunk, Tally, TestResult, fixtures, load, rows, third_party_sets};
use ot_pii::{GlinerConfig, GlinerRecognizer, NlpArtifacts, Pipeline};

fn package() -> PathBuf {
    std::env::var_os("OT_SPACY_PACKAGE").map_or_else(
        || {
            PathBuf::from(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/../../../backend/venv/lib/python3.12/site-packages/",
                "en_core_web_sm/en_core_web_sm-3.8.0"
            ))
        },
        PathBuf::from,
    )
}

/// Where `ot-spacy`'s artifacts differ from the recorded ones, if they do.
fn spacy_difference(chunk: &Chunk, nlp: &NlpArtifacts) -> Option<String> {
    let tokens: Vec<(usize, usize, &str)> = nlp
        .tokens()
        .iter()
        .map(|t| (t.idx, t.len, t.lemma.as_str()))
        .collect();
    let want: Vec<(usize, usize, &str)> = chunk
        .tokens
        .iter()
        .map(|(i, l, lemma, _)| (*i, *l, lemma.as_str()))
        .collect();
    if tokens != want {
        let at = tokens.iter().zip(&want).position(|(a, b)| a != b);
        return Some(format!("tokens/lemmas differ at {at:?}"));
    }
    let ents: Vec<(&str, usize, usize)> = nlp
        .entities()
        .iter()
        .map(|e| (e.label.as_str(), e.start, e.end))
        .collect();
    let want: Vec<(&str, usize, usize)> = chunk
        .ents
        .iter()
        .map(|(l, s, e)| (l.as_str(), *s, *e))
        .collect();
    if ents != want {
        return Some(format!("entities differ: {ents:?} vs {want:?}"));
    }
    (nlp.keywords() != chunk.keywords.as_slice()).then(|| "keywords differ".to_owned())
}

fn check(pipeline: &Pipeline, chunks: &[Chunk], gliner: Option<&GlinerRecognizer>) -> Tally {
    let mut t = Tally::default();
    for chunk in chunks {
        t.chunks += 1;
        t.spans += chunk.results.len();
        t.chars += chunk.text.chars().count();
        let started = Instant::now();
        let outcome = pipeline.nlp(&chunk.text).and_then(|nlp| {
            let got = pipeline
                .analyzer()
                .analyze_with(&chunk.text, &nlp, gliner)?;
            Ok((nlp, got))
        });
        t.elapsed += started.elapsed();
        match outcome {
            Ok((nlp, got)) => {
                if let Some(diff) = spacy_difference(chunk, &nlp) {
                    t.failures.push(format!("{}: spaCy: {diff}", chunk.id));
                }
                t.compare(chunk, rows(got));
            }
            Err(e) => t.failures.push(format!("{}: {e}", chunk.id)),
        }
    }
    t
}

#[test]
#[ignore = "needs the installed en_core_web_sm 3.8.0; run with --ignored"]
fn in_house_sets_match_presidio_with_ot_spacy() -> TestResult {
    let pipeline = Pipeline::load(&package())?;
    for name in ["pii300", "adv"] {
        let chunks = load(&fixtures().join(format!("golden_{name}.json")))?;
        check(&pipeline, &chunks, None).assert_parity(name);
    }
    let chunks = load(&fixtures().join("golden_gliner.json"))?;
    let fake = Arc::new(FakeGliner::default());
    let gliner = GlinerRecognizer::new(GlinerConfig::app(), Box::new(fake))?;
    check(&pipeline, &chunks, Some(&gliner)).assert_parity("gliner");
    Ok(())
}

#[test]
#[ignore = "needs en_core_web_sm 3.8.0 and the third-party parity sets outside git"]
fn third_party_sets_match_presidio_with_ot_spacy() -> TestResult {
    let pipeline = Pipeline::load(&package())?;
    for (name, chunks) in third_party_sets()? {
        check(&pipeline, &chunks, None).assert_parity(&name);
    }
    Ok(())
}
