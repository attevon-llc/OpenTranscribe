//! Presidio-compatible PII analysis on the CPU (`ot-pii`, v0.8.0 lanes RF-P1 and RF-P2).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` §3.1 row 9 and §11.6. This crate
//! reproduces what v0.7.0's Presidio 2.2.366 analyzer (`pii_presidio._build_analyzer`) returns
//! for the entities the app keeps (`_ENTITY_MAP`), before `_spans_from_raw` filters them: the
//! same `(entity, start, end, score, recognizer)` rows, offsets in code points, in the same
//! order, spaCy's named entities included.
//!
//! - `recognizers`: credit card, US bank number, US SSN (Presidio's and the app's own
//!   pattern), email, IBAN, IP address and phone number, as the app's registry loads them.
//! - `validators`: Luhn, IBAN mod-97 and country formats, the SSN rules, `ipaddress`.
//! - `email`: tldextract's public-suffix check over its bundled snapshot.
//! - `phone`: phonenumbers' `PhoneNumberMatcher` at leniency VALID, its parser and validity
//!   checks over its own metadata.
//! - `ner`: `SpacyRecognizer` and the entity mapping of `SpacyNlpEngine` (PERSON, LOCATION,
//!   ORGANIZATION, NRP at 0.85).
//! - [`gliner`]: the optional `GLiNERRecognizer` around a [`SpanModel`] (the model is lane
//!   RF-E4's), with Presidio's chunker (`chunker`).
//! - [`context`]: the lemma context enhancer and [`NlpArtifacts`].
//! - `dedup`: `EntityRecognizer.remove_duplicates`, also public as [`remove_duplicates`].
//! - [`Pipeline`]: `ot-spacy`'s `en_core_web_sm` and the [`Analyzer`] together, which is what
//!   `AnalyzerEngine.analyze(text, language="en")` does.
//! - `pyregex`: Python `re` and `regex` semantics on `fancy-regex`.
//!
//! No recognizer Presidio loads for another entity can change these rows: duplicate removal
//! works per entity type and the enhancer per result (the scope proof is in
//! `scripts/pii_oracle/dump_patterns.py`).
//!
//! Parity is proven against `scripts/pii_oracle/dump_patterns.py` in `tests/golden_patterns.rs`
//! (recorded spaCy output) and `tests/end_to_end.rs` (`ot-spacy` in the loop).

#![forbid(unsafe_code)]

mod chunker;
pub mod context;
mod dedup;
mod email;
pub mod gliner;
mod ner;
mod offsets;
mod phone;
mod pipeline;
mod pyregex;
mod recognizers;
mod registry;
mod unicode;
mod validators;

use std::collections::BTreeSet;
use std::sync::Arc;

pub use context::{NlpArtifacts, Token};
pub use gliner::{GlinerConfig, GlinerRecognizer, SpanModel, SpanOptions, SpanPrediction};
pub use ner::NerEntity;
pub use pipeline::{MAX_CHARS, Pipeline, chunks, lemma_is_stop_or_punct};

use crate::offsets::Offsets;
use crate::recognizers::Recognizers;
use crate::registry::Registry;
use crate::unicode::Unicode;

/// The analyzer's revision: what it returns for a text changes only with this string.
///
/// Bump the leading `ot-pii-N` on any change to the rows the analyzer returns (a recognizer,
/// the data, the enhancer, duplicate removal, the NER mapping); the rest names the behaviour
/// it reproduces. Stored beside detected spans, it tells a re-scan which spans are stale.
pub const PII_REVISION: &str = "ot-pii-1+presidio-analyzer-2.2.366+en_core_web_sm-3.8.0";

/// `EntityRecognizer.remove_duplicates`: drop zero scores, exact duplicates (the first in
/// input order survives) and results contained in a same-type result with an equal or higher
/// score; return them highest score first. For results produced outside the analyzer, so they
/// merge exactly as Presidio merges a recognizer's.
pub fn remove_duplicates(results: Vec<RecognizerResult>) -> Vec<RecognizerResult> {
    dedup::remove_duplicates(results)
}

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
    /// spaCy (`ot-spacy`) failed on the text.
    #[error("spaCy: {0}")]
    Spacy(#[from] ot_spacy::Error),
    /// The span model failed.
    #[error("span model: {0}")]
    Model(String),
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
    registry: Registry,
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
            registry: Registry::load()?,
        })
    }

    /// The recognizer names, in the order Presidio runs them (`SpacyRecognizer` included).
    pub fn recognizer_names(&self) -> Vec<&str> {
        let mut names: Vec<&str> = self
            .recognizers
            .list
            .iter()
            .map(|r| r.name.as_str())
            .collect();
        let at = self.registry.ner_at.min(names.len());
        names.insert(at, self.registry.ner.name.as_str());
        names
    }

    /// The entity types [`Analyzer::analyze`] returns (`_ENTITY_MAP`'s keys).
    pub fn entities(&self) -> &BTreeSet<String> {
        &self.registry.app
    }

    /// `AnalyzerEngine.analyze(text, language="en", nlp_artifacts=nlp)` of the app's analyzer
    /// without GLiNER: the results after context enhancement, the score threshold and duplicate
    /// removal, in Presidio's order, for the entity types in [`Analyzer::entities`].
    ///
    /// # Errors
    ///
    /// [`Error::Python`] where Presidio raises for this text, [`Error::Match`] if a pattern
    /// exhausts its backtracking budget.
    pub fn analyze(&self, text: &str, nlp: &NlpArtifacts) -> Result<Vec<RecognizerResult>, Error> {
        self.analyze_with(text, nlp, None)
    }

    /// [`Analyzer::analyze`] with `GLiNERRecognizer` registered last, as the app's analyzer is
    /// built with `use_gliner=True`.
    ///
    /// # Errors
    ///
    /// As [`Analyzer::analyze`], and the span model's error.
    pub fn analyze_with(
        &self,
        text: &str,
        nlp: &NlpArtifacts,
        gliner: Option<&GlinerRecognizer>,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let offsets = Offsets::new(text);
        let mut requested = self.registry.supported.clone();
        if let Some(g) = gliner {
            requested.extend(g.config().entities());
        }
        let ner = || {
            self.registry
                .ner
                .analyze(nlp.entities(), &requested)
                .into_iter()
                .map(|r| (None, r))
        };
        let mut raw = Vec::new();
        for (i, rec) in self.recognizers.list.iter().enumerate() {
            if i == self.registry.ner_at {
                raw.extend(ner());
            }
            raw.extend(
                self.recognizers
                    .analyze(rec, text, &offsets)?
                    .into_iter()
                    .map(|r| (Some(i), r)),
            );
        }
        if self.registry.ner_at >= self.recognizers.list.len() {
            raw.extend(ner());
        }
        if let Some(g) = gliner {
            raw.extend(g.analyze(text, &requested)?.into_iter().map(|r| (None, r)));
        }
        let threshold = self.recognizers.default_score_threshold;
        let kept = self
            .recognizers
            .enhance(nlp, raw)?
            .into_iter()
            .filter(|r| r.score >= threshold && self.registry.app.contains(&r.entity_type))
            .collect();
        Ok(dedup::remove_duplicates(kept))
    }
}
