//! Parity with v0.7.0's Presidio analyzer, chunk by chunk (`scripts/pii_oracle/dump_patterns.py`),
//! over the spaCy output the oracle recorded (tokens, lemmas, `doc.ents`).
//!
//! Every chunk must give the oracle's rows exactly: the same `(entity, start, end, recognizer)`
//! in the same order, and the same score to the bit (the plan's bar is |Δ| ≤ 1e-9; the
//! arithmetic is the same IEEE operations, so anything but equality is a defect). The keyword
//! list Presidio derives from the lemmas is checked on the way, and so is the answer `ot-spacy`'s
//! vocabulary gives for every recorded lemma. `tests/end_to_end.rs` runs `ot-spacy` instead.
//!
//! The in-house sets (PII-300 and PII-ADV) are committed; the third-party
//! sets (baseline-3 turns, the v0.7.0 baseline-3 transcripts, Earnings-21, Nemotron-PII) stay
//! outside git and are checked against `tests/fixtures/third_party.sha256` before use:
//! `cargo test -p ot-pii --test golden_patterns -- --ignored`.

mod common;

use common::{TestResult, check_recorded, fixtures, load, third_party_sets};
use ot_pii::{Analyzer, lemma_is_stop_or_punct};
use ot_spacy::lexeme::Vocab;

#[test]
fn pii300_matches_presidio() -> TestResult {
    let analyzer = Analyzer::new()?;
    let chunks = load(&fixtures().join("golden_pii300.json"))?;
    assert_eq!(chunks.len(), 300);
    check_recorded(&analyzer, &chunks).assert_parity("pii300");
    Ok(())
}

#[test]
fn adversarial_set_matches_presidio() -> TestResult {
    let analyzer = Analyzer::new()?;
    let chunks = load(&fixtures().join("golden_adv.json"))?;
    check_recorded(&analyzer, &chunks).assert_parity("adv");
    Ok(())
}

/// `vocab[lemma].is_stop or vocab[lemma].is_punct`, which `NlpArtifacts::from_document` asks
/// `ot-spacy`, against Python spaCy's answer for every lemma the oracle recorded.
#[test]
fn ot_spacy_answers_the_keyword_question_as_spacy_does() -> TestResult {
    let vocab = Vocab::default();
    let mut checked = 0;
    for name in [
        "golden_pii300.json",
        "golden_adv.json",
        "golden_gliner.json",
    ] {
        for chunk in load(&fixtures().join(name))? {
            for (_, _, lemma, filtered) in &chunk.tokens {
                let ours = lemma_is_stop_or_punct(&vocab, lemma);
                assert_eq!(ours, *filtered, "{}: lemma {lemma:?}", chunk.id);
                checked += 1;
            }
        }
    }
    assert!(checked > 10_000, "only {checked} lemmas");
    Ok(())
}

#[test]
#[ignore = "needs the third-party parity sets outside git; run with --ignored"]
fn third_party_sets_match_presidio() -> TestResult {
    let analyzer = Analyzer::new()?;
    for (name, chunks) in third_party_sets()? {
        check_recorded(&analyzer, &chunks).assert_parity(&name);
    }
    Ok(())
}
