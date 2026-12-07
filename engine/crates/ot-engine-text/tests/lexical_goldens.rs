//! The lexical tools against the goldens NLTK wrote
//! (`backend/tests/fixtures/engine_lexical/lexical.json`, made by
//! `scripts/engine_fixtures/gen_lexical_goldens.py`).
//!
//! Stems and stopword lists need nothing but the build. The Treebank rules are checked on their own
//! (`NLTKWordTokenizer().tokenize`); `word_tokenize` (Punkt's sentences first) needs NLTK's
//! `punkt_tab`: `OT_PUNKT_TAB_DIR`, else `$NLTK_DATA/tokenizers/punkt_tab`, else
//! `~/nltk_data/...`.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use ot_engine_text::Lexical;
use ot_engine_text::native::lexical::{NltkLexical, Treebank};
use serde::Deserialize;

#[derive(Deserialize)]
struct Golden {
    stopwords: BTreeMap<String, Vec<String>>,
    stems: BTreeMap<String, Vec<(String, String)>>,
    tokens: Vec<TokenCase>,
}

#[derive(Deserialize)]
struct TokenCase {
    name: String,
    text: String,
    word_tokenize: Vec<String>,
    treebank: Vec<String>,
}

fn goldens() -> Golden {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/engine_lexical/lexical.json");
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

#[test]
#[ignore = "needs NLTK's punkt_tab for the engine's Lexical backend: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data"]
fn every_stopword_list_is_nltks_in_nltks_order() {
    let lexical = NltkLexical::load(&punkt_tab()).unwrap();
    let golden = goldens();
    assert!(golden.stopwords.len() >= 32, "{}", golden.stopwords.len());
    for (language, words) in &golden.stopwords {
        assert_eq!(&lexical.stopwords(language).unwrap(), words, "{language}");
    }
    assert!(lexical.stopwords("klingon").is_err());
}

#[test]
#[ignore = "needs NLTK's punkt_tab for the engine's Lexical backend: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data"]
fn every_word_stems_as_nltks_snowball_does() {
    let lexical = NltkLexical::load(&punkt_tab()).unwrap();
    let golden = goldens();
    // Arabic is not held to NLTK: its NLTK stemmer is a different port from the Snowball project's
    // (`scripts/engine_fixtures/lexical_cases.py`, NOT_NLTK_EXACT); it must still stem.
    assert_eq!(golden.stems.len(), 14);
    assert!(!lexical.stem("arabic", &["المدرسة".into()]).unwrap()[0].is_empty());
    let mut wrong = Vec::new();
    let mut total = 0;
    for (language, pairs) in &golden.stems {
        let words: Vec<String> = pairs.iter().map(|(w, _)| w.clone()).collect();
        let got = lexical.stem(language, &words).unwrap();
        for ((word, want), got) in pairs.iter().zip(&got) {
            total += 1;
            if want != got {
                wrong.push(format!("{language}: {word:?} -> {got:?}, NLTK {want:?}"));
            }
        }
    }
    let mut by_language = BTreeMap::<&str, usize>::new();
    for line in &wrong {
        *by_language
            .entry(line.split(':').next().unwrap())
            .or_default() += 1;
    }
    assert!(
        wrong.is_empty(),
        "{} of {total} stems differ, by language {by_language:?}: {:?}",
        wrong.len(),
        wrong
            .iter()
            .filter(|w| !w.starts_with("arabic"))
            .collect::<Vec<_>>()
    );
    assert!(lexical.stem("klingon", &["a".into()]).is_err());
}

#[test]
fn the_treebank_rules_cut_as_nltk_does() {
    let treebank = Treebank::new().unwrap();
    let golden = goldens();
    let wrong: Vec<&str> = golden
        .tokens
        .iter()
        .filter(|c| treebank.tokens(&c.text).unwrap() != c.treebank)
        .map(|c| c.name.as_str())
        .collect();
    assert!(
        wrong.is_empty(),
        "{} of {} cases differ: {wrong:?}",
        wrong.len(),
        golden.tokens.len()
    );
}

#[test]
#[ignore = "needs NLTK's punkt_tab: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data"]
fn word_tokenize_splits_sentences_first_as_nltk_does() {
    let lexical = NltkLexical::load(&punkt_tab()).unwrap();
    let golden = goldens();
    let texts: Vec<String> = golden.tokens.iter().map(|c| c.text.clone()).collect();
    let got = lexical.word_tokens(&texts).unwrap();
    let wrong: Vec<&str> = golden
        .tokens
        .iter()
        .zip(&got)
        .filter(|(c, got)| c.word_tokenize != **got)
        .map(|(c, _)| c.name.as_str())
        .collect();
    assert!(
        wrong.is_empty(),
        "{} of {} cases differ: {wrong:?}",
        wrong.len(),
        golden.tokens.len()
    );
}
