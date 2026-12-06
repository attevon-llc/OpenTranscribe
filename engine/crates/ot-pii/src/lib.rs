//! Presidio-compatible PII pattern recognizers on the CPU (`ot-pii`, v0.8.0 lane RF-P1).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` §3.1 row 9 and §11.6. This crate
//! reproduces what v0.7.0's Presidio 2.2.366 analyzer (`pii_presidio._build_analyzer`) returns
//! for the entities the app keeps, before `_spans_from_raw` filters them: the same
//! `(entity, start, end, score, recognizer)` rows, offsets in code points, in the same order.
//!
//! - `recognizers`: credit card, US bank number, US SSN (Presidio's and the app's own
//!   pattern), email, IBAN, IP address and phone number, as the app's registry loads them.
//! - `validators`: Luhn, IBAN mod-97 and country formats, the SSN rules, `ipaddress`.
//! - `email`: tldextract's public-suffix check over its bundled snapshot.
//! - `phone`: phonenumbers' `PhoneNumberMatcher` at leniency VALID, its parser and validity
//!   checks over its own metadata.
//! - [`context`]: the lemma context enhancer; the tokens and lemmas come from the caller.
//! - `dedup`: `EntityRecognizer.remove_duplicates`.
//! - `pyregex`: Python `re` and `regex` semantics on `fancy-regex`.
//!
//! spaCy's NER (`SpacyRecognizer`) is not here: it is lane RF-P2, on `ot-spacy`. No recognizer
//! Presidio loads for another entity can change these rows: duplicate removal works per entity
//! type and the enhancer per result (the scope proof is in `scripts/pii_oracle/dump_patterns.py`).
//!
//! Parity is proven against `scripts/pii_oracle/dump_patterns.py` in `tests/golden_patterns.rs`.

#![forbid(unsafe_code)]

pub mod context;
mod dedup;
mod email;
mod offsets;
mod phone;
mod pyregex;
mod recognizers;
mod unicode;
mod validators;

use std::sync::Arc;

pub use context::{NlpArtifacts, Token};

use crate::offsets::Offsets;
use crate::recognizers::Recognizers;
use crate::unicode::Unicode;

/// Everything that can fail while loading the data or analysing a text.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A bundled data file did not decode or has an unexpected shape.
    #[error("data file {file}: {detail}")]
    Data {
        /// The file under `data/`.
        file: &'static str,
        /// What is wrong.
        detail: String,
    },
    /// A pattern could not be translated or compiled.
    #[error("pattern {pattern:?}: {detail}")]
    Regex {
        /// The Python source of the pattern.
        pattern: String,
        /// Why.
        detail: String,
    },
    /// A match ran out of its backtracking budget.
    #[error("matching: {0}")]
    Match(String),
    /// Presidio raises an exception out of `analyze()` for this input; so does the port.
    #[error("Presidio raises {exception} here: {detail}")]
    Python {
        /// The Python exception type.
        exception: &'static str,
        /// Where.
        detail: &'static str,
    },
}

/// One detection, as Presidio's `RecognizerResult` before `_spans_from_raw`.
#[derive(Debug, Clone, PartialEq)]
pub struct RecognizerResult {
    /// Presidio's entity type, e.g. `PHONE_NUMBER`.
    pub entity_type: String,
    /// Start offset in code points.
    pub start: usize,
    /// End offset (exclusive) in code points.
    pub end: usize,
    /// The score after validation, context enhancement and duplicate removal.
    pub score: f64,
    /// The recognizer's name (`recognition_metadata["recognizer_name"]`).
    pub recognizer: String,
}

impl RecognizerResult {
    /// `end - start`.
    pub fn len(&self) -> usize {
        self.end - self.start
    }

    /// Whether the span is empty (never, for a result Presidio returns).
    pub fn is_empty(&self) -> bool {
        self.end == self.start
    }
}

/// The analyzer: every ported recognizer, loaded once and shared across threads.
#[derive(Debug)]
pub struct Analyzer {
    recognizers: Recognizers,
}

impl Analyzer {
    /// Load the bundled data and compile the recognizers.
    ///
    /// # Errors
    ///
    /// [`Error::Data`] or [`Error::Regex`] if the bundled data is malformed (a build defect).
    pub fn new() -> Result<Self, Error> {
        let unicode = Arc::new(Unicode::load()?);
        Ok(Self {
            recognizers: Recognizers::load(unicode)?,
        })
    }

    /// The recognizer names, in the order Presidio runs them.
    pub fn recognizer_names(&self) -> Vec<&str> {
        self.recognizers
            .list
            .iter()
            .map(|r| r.name.as_str())
            .collect()
    }

    /// `AnalyzerEngine.analyze(text, language="en", nlp_artifacts=nlp)` restricted to the
    /// ported recognizers: their results after context enhancement, the score threshold and
    /// duplicate removal, in Presidio's order.
    ///
    /// # Errors
    ///
    /// [`Error::Python`] where Presidio raises for this text, [`Error::Match`] if a pattern
    /// exhausts its backtracking budget.
    pub fn analyze(&self, text: &str, nlp: &NlpArtifacts) -> Result<Vec<RecognizerResult>, Error> {
        let offsets = Offsets::new(text);
        let mut raw = Vec::new();
        for (i, rec) in self.recognizers.list.iter().enumerate() {
            raw.extend(
                self.recognizers
                    .analyze(rec, text, &offsets)?
                    .into_iter()
                    .map(|r| (i, r)),
            );
        }
        let threshold = self.recognizers.default_score_threshold;
        let enhanced = self.recognizers.enhance(nlp, raw)?;
        let kept = enhanced
            .into_iter()
            .filter(|r| r.score >= threshold)
            .collect();
        Ok(dedup::remove_duplicates(kept))
    }
}
