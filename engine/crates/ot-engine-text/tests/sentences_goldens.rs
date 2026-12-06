//! `Text.Sentences`' splitter against the goldens NLTK wrote
//! (`backend/tests/fixtures/engine_sentences/sentences.json`, made by
//! `scripts/engine_fixtures/gen_sentence_goldens.py`).
//!
//! The comparison is exact: every case's ranges, in code points, must equal NLTK's, and slicing
//! the text by them must give the sentences the oracle recorded. The cases cover the 18 languages
//! NLTK has a `punkt_tab` model for, the scripts the chunker never gave to punkt (CJK, Thai,
//! Devanagari) and the shapes of real turns. Needs the `punkt_tab` directory NLTK downloads:
//! `OT_PUNKT_TAB_DIR`, else `$NLTK_DATA/tokenizers/punkt_tab`, else `~/nltk_data/...`.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};

use ot_engine_text::SentenceSplitter;
use ot_engine_text::native::PunktSentences;
use serde::Deserialize;

#[derive(Deserialize)]
struct Golden {
    cases: Vec<Case>,
}

#[derive(Deserialize)]
struct Case {
    name: String,
    language: Option<String>,
    text: String,
    spans: Vec<(u32, u32)>,
    sentences: Vec<String>,
}

fn goldens() -> Golden {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/engine_sentences/sentences.json");
    let text = std::fs::read_to_string(&path)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

fn punkt_tab() -> PathBuf {
    let tab = |root: PathBuf| root.join("tokenizers/punkt_tab");
    let mut candidates: Vec<PathBuf> = std::env::var_os("OT_PUNKT_TAB_DIR")
        .map(PathBuf::from)
        .into_iter()
        .collect();
    if let Some(paths) = std::env::var_os("NLTK_DATA") {
        candidates.extend(std::env::split_paths(&paths).map(tab));
    }
    if let Some(home) = std::env::var_os("HOME") {
        candidates.push(tab(Path::new(&home).join("nltk_data")));
    }
    candidates
        .iter()
        .find(|dir| dir.join("english/ortho_context.tab").is_file())
        .cloned()
        .unwrap_or_else(|| panic!("NLTK punkt_tab is not installed; looked in {candidates:?}"))
}

fn slice(text: &str, (start, end): (u32, u32)) -> String {
    text.chars()
        .skip(start as usize)
        .take((end - start) as usize)
        .collect()
}

#[test]
#[ignore = "needs NLTK's punkt_tab: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data"]
fn every_case_splits_where_nltk_does() {
    let splitter = PunktSentences::load(&punkt_tab()).unwrap();
    let golden = goldens();
    let mut wrong = Vec::new();
    for case in &golden.cases {
        let got = splitter
            .split(
                std::slice::from_ref(&case.text),
                case.language.as_deref().unwrap_or(""),
            )
            .unwrap()
            .remove(0);
        let got: Vec<(u32, u32)> = got.iter().map(|r| (r.start, r.end)).collect();
        if got != case.spans {
            wrong.push(case.name.clone());
        }
        let sliced: Vec<String> = case.spans.iter().map(|s| slice(&case.text, *s)).collect();
        assert_eq!(
            sliced, case.sentences,
            "{}: the golden's own ranges",
            case.name
        );
    }
    assert!(
        wrong.is_empty(),
        "{} of {} cases differ: {wrong:?}",
        wrong.len(),
        golden.cases.len()
    );
}

#[test]
#[ignore = "needs NLTK's punkt_tab: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data"]
fn texts_are_split_independently_and_in_order() {
    let splitter = PunktSentences::load(&punkt_tab()).unwrap();
    let golden = goldens();
    let texts: Vec<String> = golden.cases.iter().map(|c| c.text.clone()).collect();
    // One language per call: the reply must be the per-text replies, in request order.
    let one = |i: usize| {
        splitter
            .split(
                &texts[i..=i],
                golden.cases[i].language.as_deref().unwrap_or(""),
            )
            .unwrap()
            .remove(0)
    };
    let batch = splitter.split(&texts, "en").unwrap();
    assert_eq!(batch.len(), texts.len());
    for (i, case) in golden.cases.iter().enumerate() {
        if case.language.as_deref() == Some("en") {
            assert_eq!(batch[i], one(i), "{}", case.name);
        }
    }
}
